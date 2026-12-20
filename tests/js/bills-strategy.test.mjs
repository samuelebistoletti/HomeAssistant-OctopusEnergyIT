// Tests of the "Bills" dashboard strategy, run with `node --test tests/js`
// (tests/test_dashboard.py runs them from pytest when node is installed).
import assert from "node:assert/strict";
import { copyFileSync, mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

// The module ships as a plain .js file without a package.json, which older
// Node versions load as CommonJS: import a copy named .mjs instead.
const source = fileURLToPath(
  new URL("../../custom_components/octopus_energy_it/frontend/octopus-energy-it-bills.js", import.meta.url),
);
const copy = join(mkdtempSync(join(tmpdir(), "octopus-bills-")), "strategy.mjs");
copyFileSync(source, copy);
const { billsDashboard, findAccounts, objectId, statisticId } = await import(pathToFileURL(copy).href);

const ROLES = ["last_bill", "amount_to_pay", "cost_year_to_date", "cost_last_12_months"];

function entity(entityId, deviceId, translationKey, platform = "octopus_energy_it") {
  return { entity_id: entityId, device_id: deviceId, translation_key: translationKey, platform };
}

/** A hass object with one account device per entry of `accounts`. */
function makeHass(accounts, language = "it") {
  const entities = {};
  const devices = {};
  for (const [index, account] of accounts.entries()) {
    const deviceId = `dev${index}`;
    devices[deviceId] = { id: deviceId, name: account.name || account.number, identifiers: [["octopus_energy_it", account.number]] };
    for (const supply of account.supplies) {
      for (const role of account.roles || ROLES) {
        const entityId = `sensor.acc${index}_${supply}_${role}`;
        entities[entityId] = entity(entityId, deviceId, `${supply}_${role}`);
      }
    }
  }
  return { locale: { language }, entities, devices };
}

function cards(view) {
  return view.sections.flatMap((section) => section.cards);
}

test("objectId follows the rule of the statistics IDs", () => {
  assert.equal(objectId("A-1B2C3D4E"), "a_1b2c3d4e");
  assert.equal(objectId("--A 12--"), "a_12");
  assert.equal(
    statisticId("A-1B2C3D4E", "gas_billed_cost"),
    "octopus_energy_it:a_1b2c3d4e_gas_billed_cost",
  );
});

test("one view with a column per supply and the summary on top", () => {
  const hass = makeHass([{ number: "A-1B2C3D4E", supplies: ["electricity", "gas"] }]);
  const dashboard = billsDashboard({}, hass);

  assert.equal(dashboard.title, "Bollette");
  assert.equal(dashboard.views.length, 1);
  const [view] = dashboard.views;
  assert.equal(view.type, "sections");
  assert.equal(view.max_columns, 2);
  assert.equal(view.sections.length, 3);
  assert.equal(view.sections[0].column_span, 2);
  assert.deepEqual(
    view.sections.slice(1).map((section) => section.cards[0].heading),
    ["Luce", "Gas"],
  );

  const charts = cards(view).filter((card) => card.type === "statistics-graph");
  assert.deepEqual(
    charts.flatMap((card) => card.entities.map((item) => item.entity)),
    [
      "octopus_energy_it:a_1b2c3d4e_electricity_billed_cost",
      "octopus_energy_it:a_1b2c3d4e_electricity_billed_cost_previous_year",
      "octopus_energy_it:a_1b2c3d4e_electricity_billed_consumption",
      "octopus_energy_it:a_1b2c3d4e_electricity_billed_consumption_previous_year",
      "octopus_energy_it:a_1b2c3d4e_gas_billed_cost",
      "octopus_energy_it:a_1b2c3d4e_gas_billed_cost_previous_year",
      "octopus_energy_it:a_1b2c3d4e_gas_billed_consumption",
      "octopus_energy_it:a_1b2c3d4e_gas_billed_consumption_previous_year",
    ],
  );
});

test("entities are found by translation key, whatever their entity ID", () => {
  const hass = makeHass([{ number: "A-1B2C3D4E", supplies: ["electricity"] }]);
  hass.entities = {
    "sensor.casa_bolletta": entity("sensor.casa_bolletta", "dev0", "electricity_last_bill"),
    "sensor.other": entity("sensor.other", "dev0", "electricity_last_bill", "other_integration"),
    "sensor.price": entity("sensor.price", "dev0", "electricity_price"),
  };
  const [account] = findAccounts(hass);

  assert.equal(account.supplies.length, 1);
  assert.equal(account.supplies[0].lastBill, "sensor.casa_bolletta");
  assert.equal(account.supplies[0].toPay, undefined);
  assert.deepEqual(account.supplies[0].periods, {});
});

test("a supply without its optional sensors leaves their cards out", () => {
  const hass = makeHass([{ number: "A-1B2C3D4E", supplies: ["gas"], roles: ["last_bill"] }]);
  const [view] = billsDashboard({}, hass).views;

  assert.equal(view.max_columns, 1);
  assert.equal(view.sections.length, 1);
  const all = cards(view);
  assert.equal(all.filter((card) => card.type === "tile").length, 1);
  assert.equal(all.filter((card) => card.type === "statistics-graph").length, 2);
  assert.ok(!all.some((card) => (card.content || "").includes("amount_to_pay")));
  assert.ok(!all.some((card) => (card.content || "").includes("ha-alert")));
});

test("every entity a card names exists", () => {
  const hass = makeHass([{ number: "A-1B2C3D4E", supplies: ["electricity", "gas"] }]);
  const [view] = billsDashboard({}, hass).views;
  for (const card of cards(view)) {
    if (card.type === "tile") {
      assert.ok(hass.entities[card.entity], card.entity);
    }
    for (const match of (card.content || "").matchAll(/'(sensor\.[a-z0-9_]+)'/g)) {
      assert.ok(hass.entities[match[1]], match[1]);
    }
  }
});

test("several accounts get a view each, and `account` keeps one", () => {
  const hass = makeHass([
    { number: "A-2222BBBB", name: "Casa al mare", supplies: ["electricity"] },
    { number: "A-1111AAAA", name: "Casa", supplies: ["electricity", "gas"] },
  ]);
  const dashboard = billsDashboard({}, hass);
  assert.deepEqual(
    dashboard.views.map((view) => [view.title, view.path]),
    [
      ["Casa", "a_1111aaaa"],
      ["Casa al mare", "a_2222bbbb"],
    ],
  );

  const one = billsDashboard({ account: "a-2222bbbb", title: "Mare" }, hass);
  assert.equal(one.title, "Mare");
  assert.deepEqual(one.views.map((view) => view.path), ["bills"]);
  assert.equal(one.views[0].max_columns, 1);
});

test("without bill entities the dashboard says so", () => {
  for (const hass of [makeHass([]), {}, undefined]) {
    const dashboard = billsDashboard({}, hass);
    assert.equal(dashboard.views.length, 1);
    assert.equal(dashboard.views[0].cards[0].type, "markdown");
  }
});

test("a device that is not an account is ignored", () => {
  const hass = makeHass([{ number: "A-1B2C3D4E", supplies: ["electricity"] }]);
  hass.devices.dev0.identifiers = [["other", "x"]];
  assert.deepEqual(findAccounts(hass), []);
});

test("English texts and number format for any other language", () => {
  const hass = makeHass([{ number: "A-1B2C3D4E", supplies: ["electricity"] }], "fr");
  const dashboard = billsDashboard({}, hass);
  assert.equal(dashboard.title, "Bills");
  const all = cards(dashboard.views[0]);
  assert.equal(all[0].type, "markdown");
  assert.ok(all[0].content.includes("All bills are paid."));
  assert.ok(!all[0].content.includes("replace(',', '_')"));

  const italian = cards(billsDashboard({}, makeHass([{ number: "A-1B2C3D4E", supplies: ["electricity"] }])).views[0]);
  assert.ok(italian[0].content.includes("replace(',', '_')"));
});

test("German texts, with the decimal comma, for German and its regional codes", () => {
  for (const language of ["de", "de-AT", "DE"]) {
    const hass = makeHass([{ number: "A-1B2C3D4E", supplies: ["electricity"] }], language);
    const dashboard = billsDashboard({}, hass);
    assert.equal(dashboard.title, "Rechnungen");
    const all = cards(dashboard.views[0]);
    assert.ok(all[0].content.includes("Alle Rechnungen sind bezahlt."));
    assert.ok(all[0].content.includes("replace(',', '_')"));
  }
});

test("a quote in a text cannot close a Jinja string", () => {
  const hass = makeHass([{ number: "A-1B2C3D4E", supplies: ["electricity"] }]);
  hass.entities["sensor.acc0_electricity_last_bill"].entity_id = "sensor.x' ~ evil ~ '";
  const content = cards(billsDashboard({}, hass).views[0])
    .map((card) => card.content || "")
    .join("\n");
  assert.ok(content.includes("'sensor.x\\' ~ evil ~ \\''"));
});

test("a text inside a Jinja string is quoted", () => {
  const hass = makeHass([{ number: "A-1B2C3D4E", supplies: ["electricity"] }]);
  const [summary] = cards(billsDashboard({}, hass).views[0]);
  assert.ok(summary.content.includes("~ ' entro il ' ~"));
});

test("the templates read only attributes the sensors have", () => {
  const snapshot = JSON.parse(
    readFileSync(new URL("../fixtures/account_sensors_snapshot.json", import.meta.url), "utf8"),
  ).intact.sensors;
  const attributes = (name) => snapshot[name].extra_state_attributes;
  const names = (content, pattern) => [...content.matchAll(pattern)].map((match) => match[1]);
  const hass = makeHass([{ number: "A-1B2C3D4E", supplies: ["electricity", "gas"] }]);
  let checked = 0;

  for (const card of cards(billsDashboard({}, hass).views[0])) {
    const content = card.content || "";
    const supply = content.includes("_gas_") ? "gas" : "electricity";
    const toPay = Object.keys(attributes(`OctopusAmountToPaySensor(${supply})`));
    for (const name of names(content, /state_attr\(p, '(\w+)'\)/g)) {
      assert.ok(toPay.includes(name), `amount to pay: ${name}`);
      checked += 1;
    }
    const lastBill = attributes(`OctopusLastBillSensor(${supply})`);
    let known = null;
    if (content.includes("a.get('compared_months')")) {
      known = Object.keys(attributes(`OctopusBilledPeriodSensor(${supply}, last_12_months)`));
    } else if (content.includes("a.get('number')")) {
      known = Object.keys(lastBill);
    }
    for (const name of known ? [...names(content, /\ba\.(?!get\b)(\w+)/g), ...names(content, /\ba\.get\('(\w+)'\)/g)] : []) {
      assert.ok(known.includes(name), `attribute: ${name}`);
      checked += 1;
    }
    if (content.includes("recent_bills")) {
      const bill = Object.keys(lastBill.recent_bills[0]);
      for (const name of [...names(content, /\bb\.(?!get\b)(\w+)/g), ...names(content, /\bb\.get\('(\w+)'\)/g)]) {
        assert.ok(bill.includes(name), `bill: ${name}`);
        checked += 1;
      }
    }
  }
  assert.ok(checked > 60, `only ${checked} attributes checked`);
});

test("in a browser the module defines the element and lists the dashboard", async () => {
  const defined = new Map();
  globalThis.HTMLElement = class {};
  globalThis.customElements = { get: (tag) => defined.get(tag), define: (tag, cls) => defined.set(tag, cls) };
  globalThis.window = globalThis;
  globalThis.document = { documentElement: { lang: "en" } };
  try {
    await import(`${pathToFileURL(copy).href}?browser`);
    // A second load (another resource URL) must not define or list it twice.
    await import(`${pathToFileURL(copy).href}?again`);
  } finally {
    delete globalThis.document;
  }

  assert.deepEqual([...defined.keys()], ["ll-strategy-dashboard-octopus-energy-it-bills"]);
  const strategy = defined.get("ll-strategy-dashboard-octopus-energy-it-bills");
  assert.equal(strategy.noEditor, true);
  assert.deepEqual(strategy.getCreateSuggestions({ locale: { language: "it" } }), {
    title: "Bollette",
    icon: "mdi:receipt-text",
  });
  const hass = makeHass([{ number: "A-1B2C3D4E", supplies: ["gas"] }]);
  assert.deepEqual(await strategy.generate({}, hass), billsDashboard({}, hass));

  assert.equal(globalThis.customStrategies.length, 1);
  const [entry] = globalThis.customStrategies;
  assert.equal(entry.type, "octopus-energy-it-bills");
  assert.equal(entry.strategyType, "dashboard");
  assert.equal(entry.name, "Octopus Energy Italy: bills");
  assert.ok(entry.description.startsWith("Electricity and gas bills"));
});

test("an attribute that may be missing is asked with get", () => {
  // The frontend renders the cards in strict mode: `a.number` on a sensor
  // without data is an error, `a.get('number')` is empty.
  const hass = makeHass([{ number: "A-1B2C3D4E", supplies: ["electricity"] }]);
  const content = cards(billsDashboard({}, hass).views[0])
    .map((card) => card.content || "")
    .join("\n");
  for (const guard of content.matchAll(/\{% (?:el)?if ([ab])\.(\w+)/g)) {
    assert.equal(guard[2], "get", guard[0]);
  }
  assert.ok(!/ if [ab]\.(?!get\b)\w+ else /.test(content));
  assert.ok(content.includes("{% elif ns.known %}"));
  assert.ok(content.includes("{% elif states(p) | is_number %}"));
});
