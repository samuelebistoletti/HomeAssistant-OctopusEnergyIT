/**
 * "Bills" dashboard strategy of the Octopus Energy Italy integration.
 *
 * Home Assistant loads this module in the browser (dashboard.py registers
 * it). The strategy builds the dashboard from the bill entities it finds in
 * the entity registry: one view per account, one column per supply, only
 * standard cards. Use it with:
 *
 *   strategy:
 *     type: custom:octopus-energy-it-bills
 *     account: A-1234ABCD   # optional: only this account
 *
 * The entities are found by integration and translation key, never by entity
 * ID, so renamed entities and any Home Assistant language work.
 *
 * No build step and no dependency: plain JavaScript, also imported by the
 * tests in tests/js (where `customElements` does not exist).
 */

export const DOMAIN = "octopus_energy_it";
export const STRATEGY_TYPE = "octopus-energy-it-bills";

const SUPPLIES = [
  { key: "electricity", icon: "mdi:lightning-bolt", color: "amber", chart: "#ffb300", unit: "kWh" },
  { key: "gas", icon: "mdi:fire", color: "deep-orange", chart: "#f4511e", unit: "Smc" },
];
const PERIODS = ["year_to_date", "last_12_months"];
const PREVIOUS_COLOR = "#9e9e9e";

const TEXT = {
  it: {
    title: "Bollette",
    pickerName: "Octopus Energy Italy: bollette",
    pickerDescription: "Bollette di luce e gas: da pagare, ultima bolletta, confronto con l'anno prima, grafici mensili e storico.",
    supply: { electricity: "Luce", gas: "Gas" },
    months: ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre"],
    monthsShort: ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"],
    dayFormat: "%d/%m/%Y",
    toPayTitle: "Bollette da pagare",
    by: "entro il",
    allPaid: "Tutte le bollette sono pagate.",
    lastBillAmount: "Importo ultima bolletta",
    stillToPay: "Ancora da pagare",
    lastBill: "Ultima bolletta",
    toPay: "Da pagare",
    paid: "Pagata: nulla da pagare",
    billedPeriod: "Periodo fatturato",
    consumption: "Consumo",
    charges: "Addebiti (IVA inclusa)",
    ofWhichVat: "di cui IVA",
    credits: "Crediti e sconti",
    billAmount: "Importo della bolletta",
    averageCost: "Costo medio (IVA inclusa)",
    billLine: "Bolletta n. {{ a.number }}, emessa il {{ day(a.issued_date) }}, scadenza {{ day(a.due_date) }}.",
    downloadPdf: "Scarica il PDF",
    noBill: { electricity: "Nessuna bolletta della luce ancora disponibile.", gas: "Nessuna bolletta del gas ancora disponibile." },
    spending: "Spesa e confronto con l'anno prima",
    periodTile: { year_to_date: "Spesa da gennaio", last_12_months: "Spesa ultimi 12 mesi" },
    periodLabel: { year_to_date: "Da gennaio", last_12_months: "Ultimi 12 mesi" },
    compared: "Confronto sui {{ n }} mesi fatturati in entrambi gli anni{% if n < a.months %} (su {{ a.months }} mesi del periodo){% endif %}:",
    thisYear: "Quest'anno",
    yearBefore: "Anno prima",
    change: "Variazione",
    unchanged: "invariata",
    cost: "Spesa",
    price: "Prezzo",
    nothingToCompare: "Nessun mese dell'anno prima da confrontare: {{ a.months }} mesi fatturati, {{ qty(a.consumption) }} {{ a.unit }}.",
    note: "<b>Spesa</b>: addebiti delle bollette, IVA inclusa, prima di crediti e sconti (anche nei grafici). <b>Prezzo</b>: la sola quota energia divisa per il consumo, senza quota fissa, oneri e IVA.",
    monthly: "Andamento mensile",
    costChart: "Spesa fatturata per mese (€, prima di crediti)",
    consumptionChart: "Consumo fatturato per mese",
    sameMonthBefore: "Stesso mese, anno prima",
    history: "Storico bollette",
    month: "Mese",
    amount: "Importo",
    status: "Stato",
    credit: "credito",
    toPayLower: "da pagare",
    paidLower: "pagata",
    noBills: "Nessuna bolletta trovata. Controlla che l'integrazione Octopus Energy Italy sia configurata e che i sensori delle bollette siano abilitati.",
  },
  en: {
    title: "Bills",
    pickerName: "Octopus Energy Italy: bills",
    pickerDescription: "Electricity and gas bills: what is left to pay, the latest bill, the comparison with the year before, monthly charts and history.",
    supply: { electricity: "Electricity", gas: "Gas" },
    months: ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"],
    monthsShort: ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
    dayFormat: "%d %b %Y",
    toPayTitle: "Bills to pay",
    by: "by",
    allPaid: "All bills are paid.",
    lastBillAmount: "Latest bill amount",
    stillToPay: "Still to pay",
    lastBill: "Latest bill",
    toPay: "To pay",
    paid: "Paid: nothing to pay",
    billedPeriod: "Billed period",
    consumption: "Consumption",
    charges: "Charges (VAT included)",
    ofWhichVat: "of which VAT",
    credits: "Credits and discounts",
    billAmount: "Bill amount",
    averageCost: "Average cost (VAT included)",
    billLine: "Bill no. {{ a.number }}, issued on {{ day(a.issued_date) }}, due on {{ day(a.due_date) }}.",
    downloadPdf: "Download the PDF",
    noBill: { electricity: "No electricity bill available yet.", gas: "No gas bill available yet." },
    spending: "Spending compared with the year before",
    periodTile: { year_to_date: "Spent since January", last_12_months: "Spent in the last 12 months" },
    periodLabel: { year_to_date: "Since January", last_12_months: "Last 12 months" },
    compared: "Compared over the {{ n }} months billed in both years{% if n < a.months %} (of the {{ a.months }} months of the period){% endif %}:",
    thisYear: "This year",
    yearBefore: "Year before",
    change: "Change",
    unchanged: "unchanged",
    cost: "Cost",
    price: "Price",
    nothingToCompare: "No month of the year before to compare: {{ a.months }} billed months, {{ qty(a.consumption) }} {{ a.unit }}.",
    note: "<b>Cost</b>: the charges of the bills, VAT included, before credits and discounts (in the charts too). <b>Price</b>: the energy charge alone divided by the consumption, without standing charge, levies and VAT.",
    monthly: "Month by month",
    costChart: "Billed cost per month (€, before credits)",
    consumptionChart: "Billed consumption per month",
    sameMonthBefore: "Same month, year before",
    history: "Bill history",
    month: "Month",
    amount: "Amount",
    status: "Status",
    credit: "credit",
    toPayLower: "to pay",
    paidLower: "paid",
    noBills: "No bill found. Check that the Octopus Energy Italy integration is set up and that the bill sensors are enabled.",
  },
  de: {
    title: "Rechnungen",
    pickerName: "Octopus Energy Italy: Rechnungen",
    pickerDescription: "Strom- und Gasrechnungen: offene Beträge, letzte Rechnung, Vergleich mit dem Vorjahr, Monatsdiagramme und Verlauf.",
    supply: { electricity: "Strom", gas: "Gas" },
    months: ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember"],
    monthsShort: ["Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"],
    dayFormat: "%d.%m.%Y",
    toPayTitle: "Offene Rechnungen",
    by: "bis",
    allPaid: "Alle Rechnungen sind bezahlt.",
    lastBillAmount: "Betrag der letzten Rechnung",
    stillToPay: "Noch zu zahlen",
    lastBill: "Letzte Rechnung",
    toPay: "Zu zahlen",
    paid: "Bezahlt: nichts zu zahlen",
    billedPeriod: "Abrechnungszeitraum",
    consumption: "Verbrauch",
    charges: "Belastungen (inkl. MwSt.)",
    ofWhichVat: "davon MwSt.",
    credits: "Gutschriften und Rabatte",
    billAmount: "Rechnungsbetrag",
    averageCost: "Durchschnittskosten (inkl. MwSt.)",
    billLine: "Rechnung Nr. {{ a.number }}, ausgestellt am {{ day(a.issued_date) }}, fällig am {{ day(a.due_date) }}.",
    downloadPdf: "PDF herunterladen",
    noBill: { electricity: "Noch keine Stromrechnung verfügbar.", gas: "Noch keine Gasrechnung verfügbar." },
    spending: "Kosten und Vergleich mit dem Vorjahr",
    periodTile: { year_to_date: "Kosten seit Januar", last_12_months: "Kosten der letzten 12 Monate" },
    periodLabel: { year_to_date: "Seit Januar", last_12_months: "Letzte 12 Monate" },
    compared: "Vergleich über die {{ n }} Monate, die in beiden Jahren abgerechnet wurden{% if n < a.months %} (von {{ a.months }} Monaten des Zeitraums){% endif %}:",
    thisYear: "Dieses Jahr",
    yearBefore: "Vorjahr",
    change: "Veränderung",
    unchanged: "unverändert",
    cost: "Kosten",
    price: "Preis",
    nothingToCompare: "Kein Monat des Vorjahres zum Vergleichen: {{ a.months }} abgerechnete Monate, {{ qty(a.consumption) }} {{ a.unit }}.",
    note: "<b>Kosten</b>: die Belastungen der Rechnungen inkl. MwSt., vor Gutschriften und Rabatten (auch in den Diagrammen). <b>Preis</b>: nur der Energieanteil geteilt durch den Verbrauch, ohne Grundgebühr, Abgaben und MwSt.",
    monthly: "Monatlicher Verlauf",
    costChart: "Abgerechnete Kosten pro Monat (€, vor Gutschriften)",
    consumptionChart: "Abgerechneter Verbrauch pro Monat",
    sameMonthBefore: "Gleicher Monat im Vorjahr",
    history: "Rechnungsverlauf",
    month: "Monat",
    amount: "Betrag",
    status: "Status",
    credit: "Guthaben",
    toPayLower: "zu zahlen",
    paidLower: "bezahlt",
    noBills: "Keine Rechnung gefunden. Prüfe, ob die Integration Octopus Energy Italy eingerichtet ist und die Rechnungssensoren aktiviert sind.",
  },
};

/** Return the texts for the user's language: Italian, German, or English for any other. */
export function texts(hass) {
  const language = String(hass?.locale?.language || hass?.language || "en").toLowerCase();
  const code = language.slice(0, 2);
  return Object.hasOwn(TEXT, code) ? TEXT[code] : TEXT.en;
}

/** Same rule as `_object_id` in statistics.py. */
export function objectId(value) {
  return String(value)
    .toLowerCase()
    .replace(/[^a-z0-9_]+/g, "_")
    .replace(/^_+|_+$/g, "");
}

export function statisticId(accountNumber, kind) {
  return `${DOMAIN}:${objectId(accountNumber)}_${kind}`;
}

/** A value inside a single-quoted Jinja string. */
function quoted(value) {
  return `'${String(value).replace(/\\/g, "\\\\").replace(/'/g, "\\'")}'`;
}

/**
 * Return the accounts that have bill entities, in a stable order.
 *
 * Each one is `{ number, name, supplies: [{ key, lastBill, toPay, periods }] }`
 * where `periods` maps a period to its entity ID. A supply needs its
 * "last bill" sensor; the other entities are optional (disabled or not
 * created).
 */
export function findAccounts(hass) {
  const byDevice = new Map();
  for (const entry of Object.values(hass?.entities || {})) {
    if (!entry || entry.platform !== DOMAIN || !entry.device_id || !entry.translation_key) {
      continue;
    }
    if (!entry.entity_id?.startsWith("sensor.")) {
      continue;
    }
    for (const supply of SUPPLIES) {
      const prefix = `${supply.key}_`;
      if (!entry.translation_key.startsWith(prefix)) {
        continue;
      }
      const role = entry.translation_key.slice(prefix.length);
      const known = role === "last_bill" || role === "amount_to_pay" || PERIODS.some((period) => role === `cost_${period}`);
      if (!known) {
        continue;
      }
      if (!byDevice.has(entry.device_id)) {
        byDevice.set(entry.device_id, {});
      }
      const found = byDevice.get(entry.device_id);
      found[supply.key] = found[supply.key] || {};
      found[supply.key][role] = entry.entity_id;
    }
  }

  const accounts = [];
  for (const [deviceId, found] of byDevice) {
    const device = hass?.devices?.[deviceId];
    const identifier = (device?.identifiers || []).find((item) => item?.[0] === DOMAIN);
    if (!identifier || typeof identifier[1] !== "string") {
      continue;
    }
    const supplies = [];
    for (const supply of SUPPLIES) {
      const roles = found[supply.key];
      if (!roles?.last_bill) {
        continue;
      }
      const periods = {};
      for (const period of PERIODS) {
        if (roles[`cost_${period}`]) {
          periods[period] = roles[`cost_${period}`];
        }
      }
      supplies.push({ ...supply, lastBill: roles.last_bill, toPay: roles.amount_to_pay, periods });
    }
    if (supplies.length) {
      accounts.push({ number: identifier[1], name: device.name_by_user || device.name || identifier[1], supplies });
    }
  }
  return accounts.sort((a, b) => a.number.localeCompare(b.number));
}

// Italian and German write 1.234,56; English 1,234.56.
function macros(t, decimalComma) {
  const swap = decimalComma ? " | replace(',', '_') | replace('.', ',') | replace('_', '.')" : "";
  return {
    num: `{% macro num(v, d=2) %}{{ ('{:,.' ~ d ~ 'f}').format(v | float(0))${swap} }}{% endmacro %}`,
    eur: "{% macro eur(v) %}{{ num(v) }} €{% endmacro %}",
    qty: "{% macro qty(v) %}{% set x = v | float(0) %}{{ num(x, 0 if x == x | round(0) else 1) }}{% endmacro %}",
    day: `{% macro day(d) %}{{ (d | as_datetime).strftime(${quoted(t.dayFormat)}) if d else '—' }}{% endmacro %}`,
    change: `{% macro change(v) %}{% if v is none %}—{% elif v > 0 %}<ha-icon icon="mdi:arrow-up"></ha-icon> +{{ num(v, 1) }} %{% elif v < 0 %}<ha-icon icon="mdi:arrow-down"></ha-icon> −{{ num(-v, 1) }} %{% else %}${t.unchanged}{% endif %}{% endmacro %}`,
  };
}

function jinjaList(values) {
  return `[${values.map(quoted).join(", ")}]`;
}

function summaryCard(account, t, m) {
  const due = account.supplies.filter((supply) => supply.toPay);
  if (!due.length) {
    return null;
  }
  const pairs = due.map((supply) => `(${quoted(t.supply[supply.key])}, ${quoted(supply.toPay)})`).join(", ");
  return {
    type: "markdown",
    text_only: true,
    grid_options: { columns: "full" },
    content: [
      m.num,
      m.eur,
      m.day,
      // "All paid" only when at least one amount is known: an unavailable
      // sensor is not a paid bill.
      "{% set ns = namespace(due=[], known=false) %}",
      `{% for name, p in [${pairs}] %}`,
      "{% if states(p) | is_number %}{% set ns.known = true %}{% endif %}",
      "{% if states(p) | float(0) > 0 %}",
      `{% set ns.due = ns.due + ['<b>' ~ name ~ '</b>: ' ~ eur(states(p)) ~ ${quoted(` ${t.by} `)} ~ day(state_attr(p, 'due_date'))] %}`,
      "{% endif %}",
      "{% endfor %}",
      "{% if ns.due %}",
      `<ha-alert alert-type="warning" title="${t.toPayTitle}">{{ ns.due | join(' · ') }}</ha-alert>`,
      "{% elif ns.known %}",
      `<ha-alert alert-type="success">${t.allPaid}</ha-alert>`,
      "{% endif %}",
    ].join("\n"),
  };
}

function tile(entity, name, icon, color) {
  return { type: "tile", entity, name, icon, color, vertical: true, grid_options: { columns: 6 } };
}

function lastBillCard(supply, t, m) {
  const status = supply.toPay
    ? [
        `{% set p = ${quoted(supply.toPay)} %}`,
        "{% if states(p) | float(0) > 0 %}",
        `<ha-alert alert-type="warning">${t.toPay} <b>{{ eur(states(p)) }}</b> ${t.by} <b>{{ day(state_attr(p, 'due_date')) }}</b></ha-alert>`,
        "{% elif states(p) | is_number %}",
        `<ha-alert alert-type="success">${t.paid}</ha-alert>`,
        "{% endif %}",
        "",
      ]
    : [];
  return {
    type: "markdown",
    content: [
      `{% set s = ${quoted(supply.lastBill)} %}`,
      "{% set st = states[s] %}{% set a = st.attributes if st else {} %}",
      `{% set months = ${jinjaList(t.months)} %}`,
      m.num,
      m.eur,
      m.qty,
      m.day,
      // The frontend renders in strict mode, where a missing attribute is an
      // error and not an empty value: a sensor without data (just after a
      // start, or without bills) must be asked with `get`.
      "{% if a.get('number') %}",
      "{% set start = a.period_start | as_datetime %}",
      `### ${t.lastBill}: {{ months[start.month - 1] }} {{ start.year }}`,
      "",
      ...status,
      "| | |",
      "|:---|---:|",
      `| ${t.billedPeriod} | {{ day(a.period_start) }} – {{ day(a.period_end) }} |`,
      `| ${t.consumption} | **{{ qty(a.consumption) }} {{ a.unit }}** |`,
      `| ${t.charges} | {{ eur(a.charges) }} |`,
      `| &nbsp;&nbsp;${t.ofWhichVat} | {{ eur(a.vat) }} |`,
      `| ${t.credits} | −{{ eur(a.credits) }} |`,
      `| **${t.billAmount}** | **{{ eur(states(s)) }}** |`,
      `| ${t.averageCost} | {{ num(a.unit_price, 4) }} €/{{ a.unit }} |`,
      "",
      t.billLine,
      // An HTML link with target="_blank" on purpose: Home Assistant opens a
      // plain Markdown link to its own address inside the dashboard, where
      // it shows nothing, instead of downloading the PDF.
      `{% if a.get('pdf_url') %}<a href="{{ a.pdf_url }}" target="_blank"><ha-icon icon="mdi:file-pdf-box"></ha-icon> ${t.downloadPdf}</a>{% endif %}`,
      "{% else %}",
      t.noBill[supply.key],
      "{% endif %}",
    ].join("\n"),
  };
}

function comparisonCard(supply, t, m) {
  const pairs = PERIODS.filter((period) => supply.periods[period])
    .map((period) => `(${quoted(supply.periods[period])}, ${quoted(t.periodLabel[period])})`)
    .join(", ");
  return {
    type: "markdown",
    content: [
      `{% set months = ${jinjaList(t.monthsShort)} %}`,
      m.num,
      m.eur,
      m.qty,
      m.change,
      `{% for s, label in [${pairs}] %}`,
      "{% set st = states[s] %}{% set a = st.attributes if st else {} %}",
      "{% if a.get('period_start') %}",
      "{% set first = a.period_start | as_datetime %}{% set last = a.period_end | as_datetime %}",
      "#### {{ label }}: {{ months[first.month - 1] }} {{ first.year }} – {{ months[last.month - 1] }} {{ last.year }}",
      "",
      "{% if a.get('compared_months') %}",
      "{% set n = a.compared_months %}",
      t.compared,
      "",
      `| | ${t.thisYear} | ${t.yearBefore} | ${t.change} |`,
      "|:---|---:|---:|:---|",
      `| ${t.cost} | {{ eur(a.compared_cost) }} | {{ eur(a.previous_cost) }} | {{ change(a.cost_change_pct) }} |`,
      `| ${t.consumption} | {{ qty(a.compared_consumption) }} {{ a.unit }} | {{ qty(a.previous_consumption) }} {{ a.unit }} | {{ change(a.consumption_change_pct) }} |`,
      `| ${t.price} €/{{ a.unit }} | {{ num(a.compared_unit_price, 4) }} | {{ num(a.previous_unit_price, 4) }} | {{ change(((a.compared_unit_price / a.previous_unit_price - 1) * 100) | round(1)) if a.get('previous_unit_price') else '—' }} |`,
      "{% else %}",
      t.nothingToCompare,
      "{% endif %}",
      "{% endif %}",
      "",
      "{% endfor %}",
      `<small>${t.note}</small>`,
    ].join("\n"),
  };
}

function chartCard(account, supply, kind, title, t) {
  return {
    type: "statistics-graph",
    title,
    chart_type: "bar",
    period: "month",
    days_to_show: 365,
    stat_types: ["change"],
    hide_legend: false,
    grid_options: { columns: "full" },
    entities: [
      { entity: statisticId(account.number, `${supply.key}_${kind}`), name: t.thisYear, color: supply.chart },
      { entity: statisticId(account.number, `${supply.key}_${kind}_previous_year`), name: t.sameMonthBefore, color: PREVIOUS_COLOR },
    ],
  };
}

function historyCard(supply, t, m) {
  return {
    type: "markdown",
    content: [
      `{% set s = ${quoted(supply.lastBill)} %}`,
      `{% set months = ${jinjaList(t.monthsShort)} %}`,
      m.num,
      m.eur,
      m.qty,
      `### ${t.history}`,
      "",
      `| ${t.month} | ${t.consumption} | ${t.amount} | ${t.status} | PDF |`,
      "|:---|---:|---:|:---|:---:|",
      "{% for b in state_attr(s, 'recent_bills') or [] -%}",
      "{% set d = b.period_start | as_datetime -%}",
      `| {{ months[d.month - 1] }} {{ d.year }} | {{ qty(b.consumption) }} {{ b.unit }} | {{ eur(b.amount) }}{% if b.get('amount') | float(0) < 0 %} (${t.credit}){% endif %} | {% if b.get('amount_remaining') | float(0) > 0 %}<ha-icon icon="mdi:clock-alert-outline"></ha-icon> ${t.toPayLower} {{ eur(b.amount_remaining) }}{% else %}<ha-icon icon="mdi:check-circle-outline"></ha-icon> ${t.paidLower}{% endif %} | {% if b.get('pdf_url') %}<a href="{{ b.pdf_url }}" target="_blank"><ha-icon icon="mdi:file-pdf-box"></ha-icon></a>{% endif %} |`,
      "{% endfor %}",
    ].join("\n"),
  };
}

function supplySection(account, supply, t, m) {
  const cards = [
    { type: "heading", heading: t.supply[supply.key], icon: supply.icon },
    tile(supply.lastBill, t.lastBillAmount, "mdi:receipt-text", supply.color),
  ];
  if (supply.toPay) {
    cards.push(tile(supply.toPay, t.stillToPay, "mdi:cash-clock", supply.color));
  }
  cards.push(lastBillCard(supply, t, m));

  const periods = PERIODS.filter((period) => supply.periods[period]);
  if (periods.length) {
    cards.push({ type: "heading", heading: t.spending, heading_style: "subtitle" });
    for (const period of periods) {
      const icon = period === "year_to_date" ? "mdi:calendar-start" : "mdi:calendar-range";
      cards.push(tile(supply.periods[period], t.periodTile[period], icon, supply.color));
    }
    cards.push(comparisonCard(supply, t, m));
  }

  cards.push(
    { type: "heading", heading: t.monthly, heading_style: "subtitle" },
    chartCard(account, supply, "billed_cost", t.costChart, t),
    chartCard(account, supply, "billed_consumption", `${t.consumptionChart} (${supply.unit})`, t),
    historyCard(supply, t, m),
  );
  return { type: "grid", cards };
}

function accountView(account, t, title, path) {
  const m = macros(t, t !== TEXT.en);
  const sections = [];
  const summary = summaryCard(account, t, m);
  if (summary) {
    sections.push({ type: "grid", column_span: account.supplies.length, cards: [summary] });
  }
  for (const supply of account.supplies) {
    sections.push(supplySection(account, supply, t, m));
  }
  return { title, path, icon: "mdi:receipt-text", type: "sections", max_columns: account.supplies.length, sections };
}

/** Build the dashboard configuration: one view per account with bills. */
export function billsDashboard(config, hass) {
  const t = texts(hass);
  const title = typeof config?.title === "string" && config.title ? config.title : t.title;
  let accounts = findAccounts(hass);
  if (typeof config?.account === "string" && config.account) {
    const wanted = objectId(config.account);
    accounts = accounts.filter((account) => objectId(account.number) === wanted);
  }
  if (!accounts.length) {
    return {
      title,
      views: [{ title, path: "bills", icon: "mdi:receipt-text", cards: [{ type: "markdown", content: t.noBills }] }],
    };
  }
  const single = accounts.length === 1;
  return {
    title,
    views: accounts.map((account) =>
      accountView(account, t, single ? title : account.name, single ? "bills" : objectId(account.number)),
    ),
  };
}

if (typeof customElements !== "undefined") {
  class OctopusEnergyItBillsStrategy extends HTMLElement {
    // Nothing to configure in the UI: the optional `account` is set in YAML.
    static noEditor = true;

    static getCreateSuggestions(hass) {
      return { title: texts(hass).title, icon: "mdi:receipt-text" };
    }

    static async generate(config, hass) {
      return billsDashboard(config, hass);
    }
  }

  const tag = `ll-strategy-dashboard-${STRATEGY_TYPE}`;
  if (!customElements.get(tag)) {
    customElements.define(tag, OctopusEnergyItBillsStrategy);
  }

  // Lists the dashboard in the "new dashboard" dialog (Home Assistant 2026.5+).
  // `hass` does not exist yet when the module loads: the language is the one
  // of the page, else of the browser.
  const language = (typeof document !== "undefined" && document.documentElement?.lang) || (typeof navigator !== "undefined" && navigator.language) || "";
  const t = texts({ language });
  window.customStrategies = window.customStrategies || [];
  if (!window.customStrategies.some((item) => item.type === STRATEGY_TYPE && item.strategyType === "dashboard")) {
    window.customStrategies.push({
      type: STRATEGY_TYPE,
      strategyType: "dashboard",
      name: t.pickerName,
      description: t.pickerDescription,
      documentationURL: "https://github.com/samuelebistoletti/HomeAssistant-OctopusEnergyIT#dashboard-bollette",
    });
  }
}
