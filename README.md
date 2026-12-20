# Integrazione Octopus Energy Italy per Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)
![installation_badge](https://img.shields.io/badge/dynamic/json?color=41BDF5&logo=home-assistant&label=utenti&suffix=%20installs&cacheSeconds=15600&url=https://analytics.home-assistant.io/custom_integrations.json&query=%24.octopus_energy_it.total)

> 🎁 Stai scegliendo una nuova wallbox? Approfitta del **10% di sconto** su Trydan o Trydan Pro nello store ufficiale V2C al ([link](https://v2charge.com/store/it/)) con il codice `INTEGRATIONTRYDAN10`, per maggiori informazioni visita: [https://samuele.bistoletti.me/v2c-discount-code/](https://samuele.bistoletti.me/v2c-discount-code/)

> 🎁 Se devi attivare un nuovo abbonamento con Octopus Energy puoi usare questo [link](https://octopusenergy.it/octo-friends/airy-queen-959): otterrai **uno sconto fino a 50 €**, per maggiori informazioni visita: [https://samuele.bistoletti.me/octopus-energy-referral/](https://samuele.bistoletti.me/octopus-energy-referral/)

Questa integrazione personalizzata utilizza le API GraphQL di Octopus Energy Italy per portare in Home Assistant saldi, tariffe, punti di prelievo, dispositivi SmartFlex e preferenze di ricarica.

La documentazione ufficiale è disponibile sul [developer portal Octopus Energy Italy](https://developer.oeit-kraken.energy/).

Se utilizzi **Intelligent Octopus** con una **wallbox V2C** ([https://v2charge.com/it/](https://v2charge.com/it/)), questa integrazione ti consente di collegare **Home Assistant** al servizio **Octopus Energy Italy**, delegando a **Intelligent Octopus** la gestione ottimizzata delle ricariche in base agli orari energetici più convenienti e ai target di ricarica impostati direttamente nel servizio.

A differenza dell'integrazione nativa tra V2C e Home Assistant, questa soluzione utilizza **Intelligent Octopus** come motore di ottimizzazione, permettendo di monitorare e controllare da Home Assistant i target di ricarica e le sessioni gestite automaticamente da Octopus Energy.

Se vuoi connettere Home Assistant direttamente al cloud V2C, prova l'integrazione complementare [HomeAssistant-V2C-Cloud](https://github.com/samuelebistoletti/HomeAssistant-V2C-Cloud): porta in HA telemetrie e controlli nativi della wallbox.

Per saperne di più sui miei progetti vai su [https://samuele.bistoletti.me/](https://samuele.bistoletti.me/).

---

## Caratteristiche principali

- **Copertura completa dei dati italiani** – recupero di account, ledger, proprietà, punti di prelievo, prodotti e finestre SmartFlex pubblicati dalle API ufficiali di Octopus Energy Italy.
- **Gestione multi-account** – rilevamento automatico di tutti i conti collegati alle credenziali e suddivisione dei dati per ciascuno di essi.
- **Tariffe dettagliate per luce e gas** – esposizione del prodotto attivo, dei prezzi base/F2/F3, delle quote fisse, dell'unità di misura (incluso il prezzo gas in €/m³) e dei link ai termini contrattuali.
- **Bollette** – ultima bolletta di luce e gas con dettagli e link al PDF, importo ancora da pagare con la scadenza, evento a ogni nuova bolletta e storico mensile di consumi e costi fatturati.
- **Monitoraggio POD e PDR** – stato fornitura, date di attivazione, presenza del contatore smart e motivazioni di eventuale cessazione.
- **Funzionalità SmartFlex** – stato dispositivi, limiti di carica, finestre di dispatch correnti/future e capacità della batteria del veicolo.
- **Interfaccia in tre lingue** – nomi delle entità e stati di POD, PDR ed EV disponibili in italiano, inglese e tedesco con descrizioni leggibili.
- **Aggiornamenti integrati in Home Assistant** – utilizzo del DataUpdateCoordinator, registrazione automatica delle entità e servizi dedicati per aggiornare le preferenze di ricarica.

## Prerequisiti

- Account cliente Octopus Energy Italy con accesso al portale clienti.
- Home Assistant 2025.11.0 o successivo.
- Facoltativo: attivare il debug in `configuration.yaml` per indagare eventuali problemi API.

```yaml
logger:
  logs:
    custom_components.octopus_energy_it: debug
```

> [!WARNING]  
>Se utilizzi un DNS personalizzato, potrebbero verificarsi problemi di collegamento all’API di Octopus Energy Italy, con errori di login anche quando le credenziali inserite sono corrette.
>In questo caso, è necessario aggiungere al tuo DNS la seguente regola di esclusione: `@@||oeit-kraken.energy^v`

## Installazione

### HACS (consigliata)

1. In HACS cerca "Octopus Energy Italy" e installa l'integrazione.
2. Riavvia Home Assistant quando richiesto.
3. Configura l'integrazione da **Impostazioni → Dispositivi e servizi → Aggiungi integrazione**.

### Installazione manuale

1. Copia la cartella `custom_components/octopus_energy_it` nella directory `custom_components` della tua istanza Home Assistant.
2. Riavvia Home Assistant.
3. Segui la procedura guidata da **Impostazioni → Dispositivi e servizi → Aggiungi integrazione**.

## Configurazione iniziale

1. Seleziona **Octopus Energy Italy** tra le integrazioni disponibili.
2. Inserisci e-mail e password utilizzate sul portale clienti Octopus Energy Italy.
3. La procedura convalida le credenziali, recupera i numeri di conto e li memorizza nella config entry.
4. Le entità vengono create dopo il primo aggiornamento del coordinatore (circa 60 secondi).

## Modello dati gestito

- **Accounts & Ledgers** – saldi per elettricità, gas, calore e altri ledger (es. canone TV).
- **Proprietà e punti di prelievo** – POD, PDR, stato di fornitura, date di enrolment, dati smart meter e motivazioni di cancellazione.
- **Prodotti** – prodotti attivi e storici con prezzi dettagliati, oneri, unità, tipologia tariffaria, termini contrattuali e periodo di validità.
- **Dispositivi & preferenze** – dispositivi SmartFlex, stato di sospensione, programmi di ricarica e target percentuale.
- **Dispatch SmartFlex** – finestre di carica pianificate e completate per automazioni di ricarica intelligente.

## Entità esposte

### Sensori binari

- `binary_sensor.octopus_<account>_intelligent_dispatching` – `on` se è attiva una finestra di dispatch in questo momento.

### Sensori

**Tariffe e prodotti**

| Entità | Unità | Attributi extra |
| --- | --- | --- |
| `sensor.octopus_<account>_electricity_price` | €/kWh | — |
| `sensor.octopus_<account>_electricity_price_f2` | €/kWh | — |
| `sensor.octopus_<account>_electricity_price_f3` | €/kWh | — |
| `sensor.octopus_<account>_electricity_product` | testo | `account_number`, `product_code`, `product_type`, `product_description`, `agreement_id`, `valid_from`, `valid_to`, `is_time_of_use`, `terms_url`, `price_base`, `price_f2`, `price_f3`, `price_unit`, `standing_charge_annual`, `standing_charge_units`, `linked_agreements` |
| `sensor.octopus_<account>_electricity_standing_charge` | €/anno | — |
| `sensor.octopus_<account>_gas_price` | €/m³ | — |
| `sensor.octopus_<account>_gas_product` | testo | `account_number`, `product_code`, `product_type`, `product_description`, `agreement_id`, `valid_from`, `valid_to`, `terms_url`, `price_base`, `price_unit`, `standing_charge_annual`, `standing_charge_units`, `linked_agreements` |
| `sensor.octopus_<account>_gas_standing_charge` | €/anno | — |

**Letture e stato dei contatori**

| Entità | Unità | Attributi extra |
| --- | --- | --- |
| `sensor.octopus_<account>_electricity_last_reading` | kWh | `period_start`, `period_end`, `data_source`, `unit_of_measurement`, `register_start_value`, `register_end_value` |
| `sensor.octopus_<account>_electricity_last_daily_reading` | kWh | `period_start`, `period_end`, `data_source`, `unit_of_measurement`, `register_start_value`, `register_end_value` |
| `sensor.octopus_<account>_electricity_last_reading_date` | data | — |
| `sensor.octopus_<account>_electricity_meter_status` | testo | `account_number`, `pod`, `supply_point_id`, `enrollment_status`, `enrollment_started_at`, `supply_started_at`, `is_smart_meter`, `cancellation_reason`, `distributor_phone_number` (numero del distributore per i guasti) |
| `sensor.octopus_<account>_gas_last_reading` | m³ | `recorded_at`, `measurement_type`, `measurement_source`, `unit_of_measurement` |
| `sensor.octopus_<account>_gas_last_reading_date` | data | — |
| `sensor.octopus_<account>_gas_meter_status` | testo | `account_number`, `pdr`, `enrollment_status`, `enrollment_started_at`, `supply_started_at`, `is_smart_meter`, `cancellation_reason` |

Nota: `electricity_last_reading` è la lettura cumulativa del contatore (adatta alla dashboard Energia di HA), mentre `electricity_last_daily_reading` rappresenta il consumo dell'ultimo intervallo giornaliero.

**Saldi e contratti**

- `sensor.octopus_<account>_electricity_balance`, `sensor.octopus_<account>_gas_balance`, `sensor.octopus_<account>_heat_balance` e `sensor.octopus_<account>_<ledger>_balance` riportano i saldi monetari forniti dall'API. Il saldo è la differenza tra quanto Octopus ha addebitato e quanto hai pagato: un valore **negativo** è un importo addebitato e non ancora pagato (per esempio l'ultima bolletta, non ancora scaduta e non ancora addebitata in conto, o consumi già registrati ma non ancora fatturati); un valore positivo è un credito. Per questo può essere diverso da zero anche quando l'area clienti mostra 0,00 € perché non c'è ancora nulla di scaduto.
- `sensor.octopus_<account>_electricity_contract_start`, `_electricity_contract_end` e `_electricity_contract_days_until_expiry` espongono rispettivamente data di attivazione, data di termine e giorni residui del contratto luce (equivalenti disponibili per il gas).
- `sensor.octopus_<account>_vehicle_battery_size` indica la capacità stimata dell'accumulatore e fornisce gli attributi `account_number`, `device_id`, `device_name`, `vehicle_model`.

**Bollette**

Per ogni fornitura (luce e gas) che ha almeno una bolletta:

- `sensor.octopus_<account>_<electricity|gas>_last_bill` (*Ultima bolletta luce/gas*): importo dell'ultima bolletta (addebiti meno accrediti, IVA inclusa). Negli attributi: numero, data di emissione, periodo, scadenza, importo residuo (`amount_remaining`), addebiti, accrediti, IVA, consumo e unità (kWh o Smc), quota energia, quota fissa, prezzo medio per unità (`unit_price`, tasse e quota fissa incluse), le ultime 12 bollette (`recent_bills`, ognuna con il proprio `pdf_url`) e `pdf_url`. `pdf_url` è un link che apre il PDF della bolletta: è firmato da Home Assistant, funziona anche senza login (per esempio dall'app) e vale 24 ore, quindi non va condiviso. In una card Markdown usa un link HTML con `target="_blank"`: un normale link Markdown verso l'indirizzo di Home Assistant viene aperto dentro la dashboard, dove non mostra nulla. Per esempio, con l'ID entità del tuo sensore: `<a href="{{ state_attr('sensor.<id_del_sensore_ultima_bolletta_luce>', 'pdf_url') }}" target="_blank">Apri il PDF</a>`.
- `sensor.octopus_<account>_<electricity|gas>_amount_to_pay` (*Luce/Gas da pagare*): quanto resta da pagare sulle bollette della fornitura, 0 se è tutto pagato. Negli attributi la scadenza più vicina (`due_date`) e le bollette non ancora pagate. A differenza del saldo, non conta i consumi registrati ma non ancora fatturati.
- `event.octopus_<account>_new_bill` (*Nuova bolletta*): evento `new_bill` a ogni bolletta emessa, con numero, fornitura, periodo, importo, residuo, scadenza e consumo. Alla prima installazione le bollette già emesse non generano eventi; dopo un riavvio vengono segnalate quelle emesse mentre Home Assistant era spento. Ogni bolletta viene segnalata una sola volta.

- `sensor.octopus_<account>_<electricity|gas>_cost_year_to_date` (*Spesa luce/gas da inizio anno*) e `_cost_last_12_months` (*Spesa luce/gas ultimi 12 mesi*): spesa fatturata dei mesi dell'anno in corso e degli ultimi 12 mesi fatturati. Negli attributi: periodo, consumi, prezzo variabile medio (`unit_price`: quota energia diviso consumo, IVA e quota fissa escluse) e il confronto con gli stessi mesi dell'anno prima (`previous_cost`, `previous_consumption`, `previous_unit_price`, `cost_change_pct`, `consumption_change_pct`). Le variazioni contano solo i mesi fatturati in entrambi gli anni (`compared_months`), così un contratto iniziato a metà anno o un mese non ancora fatturato non le falsano. Il prezzo variabile mostra l'andamento del prezzo anche quando i consumi cambiano molto.

Le bollette vengono lette ogni 6 ore. Per le statistiche mensili vedi "Statistiche per la Dashboard Energia".

#### Dashboard bollette

L'integrazione porta con sé una dashboard pronta per le bollette, fatta solo con card standard. Per luce e gas mostra:

- quanto resta da pagare, in cima;
- l'ultima bolletta con il suo stato e il link al PDF;
- la spesa da inizio anno e degli ultimi 12 mesi, confrontata con l'anno prima;
- i grafici mensili di costo e consumo fatturati, affiancati all'anno prima;
- le ultime 12 bollette con il PDF di ciascuna.

Si installa e si aggiorna con l'integrazione e trova da sola account e forniture: non c'è nessun ID entità da modificare. Per aggiungerla:

- **Home Assistant 2026.5 o successivo**: **Impostazioni → Plance → Aggiungi plancia** e scegli *Octopus Energy Italy: bollette* tra le *Plance della comunità*.
- **Versioni precedenti**: crea una plancia vuota, apri l'editor di configurazione (matita → menu ⋮ → *Editor di configurazione testuale*) e incolla:

  ```yaml
  strategy:
    type: custom:octopus-energy-it-bills
  ```

Con più account ogni account ha la sua vista; per mostrarne uno solo aggiungi `account: A-1234ABCD` sotto `type`. I testi sono in italiano o in tedesco secondo la lingua di Home Assistant, in inglese con qualsiasi altra lingua. Se dopo un aggiornamento dell'integrazione la dashboard non compare nell'elenco, ricarica la pagina del browser forzando la cache (Ctrl+Shift+R, su Mac Cmd+Shift+R): il browser può tenere la pagina salvata prima dell'aggiornamento.

Per modificarla premi la matita (*Modifica la plancia*) e conferma *Prendi il controllo*: diventa una plancia normale, che però non segue più gli aggiornamenti dell'integrazione.

**SmartFlex e dispatch**

| Entità | Unità | Attributi extra |
| --- | --- | --- |
| `sensor.octopus_<account>_ev_charge_status` | testo | `account_number`, `device_id`, `device_name`, `device_model`, `battery_capacity_kwh`, `status_current_state`, `status_is_suspended`, `preferences_mode`, `preferences_unit`, `preferences_target_type`, `allow_grid_export`, `schedules`, `target_day_of_week`, `target_time`, `target_percentage`, `boost_active`, `boost_available` |
| `sensor.octopus_<account>_ev_next_dispatch_start` | timestamp | `end`, `energy_kwh`, `type` — orario di inizio della prossima finestra di carica pianificata |
| `sensor.octopus_<account>_ev_next_dispatch_end` | timestamp | `start`, `energy_kwh`, `type` — orario di fine della prossima finestra di carica pianificata |
| `sensor.octopus_<account>_ev_planned_dispatches` | numero | `dispatches` (lista completa), `current_start`, `current_end` — conteggio delle finestre future; espone anche la finestra attiva corrente |

> I sensori e i controlli dedicati a SmartFlex compaiono solo per i dispositivi Intelligent Octopus supportati.

**Tariffe pubbliche**

Per ogni tariffa riportata sul sito Octopus viene creato un sensore dedicato `sensor.octopus_energy_public_tariffs_<nome_tariffa_slug>`, incluse le offerte PLACET.

| Attributo | Descrizione |
| --- | --- |
| `code` | Codice prodotto Octopus come riportato sul sito |
| `name` | Nome esteso della tariffa |
| `type` | Tipo GraphQL (`ElectricityProduct`, `GasProduct`, ecc.) |
| `product_type` | Categoria della tariffa (residenziale, business, ecc.) |
| `description` | Breve descrizione commerciale |
| `terms_url` | Link ai termini e condizioni ufficiali |
| `charge_f1`, `charge_f2`, `charge_f3` | Prezzi €/kWh o €/Smc per fascia |
| `standing_charge_annual` | Quota fissa annuale nella valuta originaria |

**Confronto con le offerte pubbliche**

`sensor.octopus_<account>_<electricity|gas>_offer_comparison` (*Risparmio con altra offerta luce/gas*) ricalcola i tuoi consumi reali con ogni offerta pubblica a prezzo fisso e con la tua offerta attuale. Per la luce usa i consumi per fascia F1/F2/F3 degli ultimi 365 giorni, per il gas i consumi fatturati degli ultimi 12 mesi. Il valore è quanto avresti risparmiato nel periodo con l'offerta più conveniente: **positivo** se un'offerta costa meno della tua, **negativo** se la tua è già la più conveniente. Negli attributi: periodo, consumi (per la luce anche per fascia), costo con la tua offerta e i prezzi con cui è calcolato (`current_price`, `current_price_f2`/`current_price_f3` se l'offerta ha fasce, `current_standing_charge_annual`), offerta più conveniente e la classifica di tutte le offerte (`offers`, ognuna con costo, risparmio, prezzo `price` in €/kWh o €/Smc, `price_f2`/`price_f3` se l'offerta ha fasce, e quota fissa annua `standing_charge_annual`).

Il confronto è una stima e considera solo ciò che cambia tra un'offerta e l'altra, cioè prezzo della materia prima e quota fissa (rapportata al periodo). Trasporto, oneri di sistema e imposte sono uguali per tutte le offerte e non sono inclusi, quindi i costi non sono il totale della bolletta. Applica i prezzi di oggi a tutto il periodo. Un'offerta in elenco può avere lo stesso nome della tua e un costo diverso: è la versione in vendita oggi, al prezzo di oggi, mentre la tua resta al prezzo del tuo contratto; i prezzi negli attributi mostrano la differenza. Le offerte PLACET a prezzo fisso sono nel confronto con i prezzi pubblicati da Octopus. Le offerte indicizzate (Flex, PLACET variabile) sono escluse perché il loro prezzo dipende dal PUN/PSV, che l'API non fornisce; se la tua offerta è indicizzata il risparmio non è calcolabile e compaiono solo i costi delle offerte. I sensori compaiono quando ci sono i dati che servono: i consumi giornalieri per la luce, le bollette per il gas.

I prezzi vengono aggiornati ogni ora. Se il sito delle tariffe non risponde, il retry avviene automaticamente ogni 5 minuti utilizzando l'ultimo valore valido come cache; i sensori non passano mai in stato Unknown durante un'interruzione temporanea del sito.

- `sensor.<account>_ultima_sessione_di_ricarica_<dispositivo>` (senza il nome del dispositivo se installata prima della 1.4.0) – energia caricata nell'ultima sessione (kWh) di ogni auto o caricatore; attributi `start`, `end`, `session_type` (smart/boost), variazione dello stato di carica e, se fornito da Kraken, `cost`. Aggiornato ogni 15 minuti.

### Number

- `number.octopus_<account>_<device_id>_charge_target` – imposta il target di ricarica SmartFlex (10–100%, passi da 1). L'aggiornamento viene propagato al coordinatore condiviso, che mantiene coerenti sensori e controlli.
- `number.octopus_<account>_smart_charging_discount` – sconto Intelligent Octopus (%, predefinito 30) usato per stimare il risparmio delle ricariche smart (vedi "Statistiche per la Dashboard Energia"). L'API non lo fornisce: allinealo al regolamento in vigore o alla bolletta. Creato solo se l'account ha un'auto o un caricatore.
- `number.octopus_<account>_min_dispatch_duration` (*Durata minima ricarica pianificata*) – minuti, predefinito 0: le ricariche pianificate più brevi vengono ignorate dal sensore binario di dispatch e dai sensori delle ricariche pianificate (restano nello storico). Utile se Octopus pianifica brevi finestre che non vuoi usare nelle automazioni. Creato solo se l'account ha un'auto o un caricatore.

### Select

- `select.octopus_<account>_<device_id>_target_time_select` – seleziona l'orario di completamento SmartFlex. Le opzioni sono generate in base ai limiti `timeFrom`/`timeTo` e allo `timeStep` restituiti dall'API.

### Switch

- `switch.octopus_<account>_<device_id>_ev_charge_smart_control` – sospende o riattiva il controllo intelligente del dispositivo. Contiene `<device_id>` per supportare correttamente più veicoli sullo stesso account.
- `switch.octopus_<account>_<device_id>_boost_charge` – avvia o annulla il boost immediato quando disponibile (solo per dispositivi con `deviceType` `ELECTRIC_VEHICLES` o `CHARGE_POINTS`).

### Servizi

- `octopus_energy_it.set_device_preferences`
  - `device_id`: ID del dispositivo (obbligatorio)
  - `target_percentage`: valore 10–100 con passi da 1 (obbligatorio)
  - `target_time`: orario di conclusione (`HH:MM`) entro la finestra consentita dal dispositivo (di solito 04:00–11:00 o 04:00–17:00) (obbligatorio)
- `octopus_energy_it.boost_charge` – avvia una ricarica immediata (boost)
  - `device_id`: ID del dispositivo (obbligatorio)
  - `target_percentage`: ferma il boost a questo livello di carica, 10–100 (facoltativo)
  - `end_time`: ferma il boost a questo orario, arrotondato per eccesso alla mezz'ora (Octopus accetta solo :00 e :30) (facoltativo)

- `octopus_energy_it.submit_gas_reading` – invia l'autolettura del contatore gas (riservata agli amministratori di Home Assistant: funziona dalle automazioni e dagli script avviati da un'automazione o da un amministratore)
  - `reading`: valore del contatore in m³ interi, solo le cifre nere (obbligatorio)
  - `reading_date`: data della lettura, oggi se omessa (facoltativo)
  - `account_number`: serve solo con più account Octopus con fornitura gas (facoltativo)

- `octopus_energy_it.get_dispatch_history` – restituisce le ricariche pianificate (dispatch) e le sessioni di ricarica di un dispositivo in un intervallo, da usare con `response_variable`. Octopus mostra solo le ricariche ancora pianificate: l'integrazione le conserva per 7 giorni, così si può ricostruire per esempio perché l'auto stava caricando alle 03:00. Ogni dispatch riporta inizio, fine, tipo, energia prevista e quando è stato visto pianificato la prima e l'ultima volta (se sparisce dal piano prima della fine è stato annullato o accorciato).
  - `device_id`: ID del dispositivo (obbligatorio)
  - `start`: inizio dell'intervallo; da solo, il momento da verificare (facoltativo)
  - `end`: fine dell'intervallo; senza `start` e `end`, le ultime 24 ore (facoltativo)

- `octopus_energy_it.get_bill_pdf` – restituisce un link temporaneo (circa un'ora) al PDF di una bolletta, da usare con `response_variable` in uno script o un'automazione (riservata agli amministratori di Home Assistant)
  - `bill_number`: numero della bolletta, per esempio `KE-26-1B2C3D4E-011`; l'ultima se omesso (facoltativo)
  - `commodity`: `electricity` o `gas`, per l'ultima bolletta di una sola fornitura (facoltativo)
  - `account_number`: serve solo con più account Octopus (facoltativo)
  - Risposta: `bill_number`, `commodity`, `issued_date`, `filename`, `url`, `expires_at`

Le entità dei dispositivi smart (switch, number, select) vengono create solo se il dispositivo supporta la funzione corrispondente secondo Kraken (`capabilities`). Se Octopus perde il collegamento con l'auto o il caricatore (autenticazione fallita, connessione persa da più di un'ora, dispositivo scollegato dal produttore), compare una segnalazione in **Impostazioni → Sistema → Riparazioni** che indica se ricollegarlo dall'app Octopus o rimuoverlo e aggiungerlo di nuovo. Si chiude da sola quando il collegamento torna attivo.

Se un contratto viene chiuso e il suo account non è più nel tuo login Octopus, puoi eliminarne il dispositivo dalla pagina del dispositivo (**Elimina**): finché Octopus lo restituisce, l'eliminazione non è permessa.

### Diagnostica

I sensori diagnostici *Dati account aggiornati*, *Letture aggiornate*, *Bollette aggiornate* e *Sessioni di ricarica aggiornate* (le sessioni solo con un'auto o un caricatore) indicano quando l'integrazione ha letto con successo quei dati l'ultima volta. Sono disattivati di default: si attivano dalla pagina del dispositivo, nella sezione *Diagnostica*. Servono per esempio in un'automazione che avvisa se le letture non si aggiornano da giorni.

Da **Impostazioni → Dispositivi e servizi → Octopus Energy Italy → ⋮ → Scarica diagnostica** si ottiene un file con dati personali, credenziali, POD/PDR e numeri di account oscurati, le ultime letture grezze del contatore e il consumo dei punti API orari. Allegalo alle segnalazioni di problemi.

## Frequenza di aggiornamento

- Stato di auto e caricatore e ricariche pianificate: ogni **30 secondi**.
- Account, saldi, tariffe e contratti: ogni **15 minuti**.
- Letture del contatore luce e gas: ogni **30 minuti** (Octopus le pubblica una volta al giorno o al mese).
- Sessioni di ricarica: ogni **15 minuti** (le ultime 10); al primo avvio viene letto tutto lo storico disponibile.
- Bollette: ogni **6 ore** (Octopus emette una bolletta al mese per fornitura).

Octopus limita le richieste per utente, e i limiti sono condivisi con l'app Octopus: per questo l'intervallo non è configurabile. Per un aggiornamento immediato usa l'azione `homeassistant.update_entity` su un'entità dell'integrazione. Il consumo dei limiti è visibile nella diagnostica.

## Statistiche per la Dashboard Energia

Le letture del contatore arrivano all'API con qualche giorno di ritardo, quindi i sensori cambiano valore nel giorno del polling e non in quello del consumo reale. Per avere i giorni corretti nella Dashboard Energia l'integrazione importa anche delle **statistiche esterne**, con il consumo attribuito al giorno a cui appartiene:

| Statistica | Unità | Note |
|---|---|---|
| `octopus_energy_it:<account>_electricity_consumption` | kWh | Consumo elettrico giornaliero dalle letture del contatore |
| `octopus_energy_it:<account>_electricity_consumption_f1`, `_f2`, `_f3` | kWh | Consumo elettrico giornaliero di ogni fascia oraria, fornito da Octopus per tutto lo storico della fornitura |
| `octopus_energy_it:<account>_electricity_cost` | EUR | Costo della materia prima: kWh di ogni fascia × prezzo di quella fascia nell'offerta valida quel giorno, quindi corretto anche per le tariffe a fasce e dopo un cambio di offerta. Non calcolato per le tariffe indicizzate (Flex, PLACET variabile): il loro prezzo dipende dal PUN, che l'API non fornisce |
| `octopus_energy_it:<account>_gas_consumption` | m³ | Consumo gas tra due letture, attribuito al giorno della lettura precedente |
| `octopus_energy_it:<account>_electricity_billed_consumption`, `_gas_billed_consumption` | kWh, m³ | Consumo **fatturato** di ogni mese, dalle bollette (il gas è fatturato in Smc, riportati come m³) |
| `octopus_energy_it:<account>_electricity_billed_cost`, `_gas_billed_cost` | EUR | Costo **fatturato** di ogni mese per la fornitura, IVA e quota fissa incluse, come addebitato in bolletta; senza accrediti (premi, bonus) e senza canone RAI |
| `octopus_energy_it:<account>_<electricity\|gas>_billed_cost_previous_year`, `_billed_consumption_previous_year` | EUR, kWh/m³ | I valori fatturati spostati avanti di 12 mesi, fino al mese corrente: in un grafico mensile affiancano ogni mese allo stesso mese dell'anno prima |
| `octopus_energy_it:<account>_<dispositivo>_smart_charging` | kWh | Energia delle ricariche smart di un'auto o caricatore, distribuita sulle ore della sessione |
| `octopus_energy_it:<account>_<dispositivo>_boost_charging` | kWh | Energia delle ricariche "Ricarica adesso" (boost), a prezzo pieno |
| `octopus_energy_it:<account>_<dispositivo>_smart_charging_saving` | EUR | Risparmio **stimato**: kWh smart × prezzo attuale × sconto Intelligent Octopus; solo per tariffe monorarie |

Per usarle: **Impostazioni → Dashboard → Energia**, aggiungi la statistica *Octopus … electricity consumption* come consumo dalla rete (e, se vuoi, *… electricity cost* come costo), e *Octopus … gas consumption* per il gas. L'import è incrementale: al primo avvio vengono recuperati gli ultimi giorni disponibili (per le fasce F1/F2/F3 e il costo, tutto lo storico), poi solo i periodi nuovi. I consumi per fascia arrivano da Octopus con circa due giorni di ritardo; l'API italiana non fornisce consumi orari o al quarto d'ora.

Le statistiche **fatturate** coprono tutto lo storico delle bollette, una riga per mese attribuita al primo giorno del mese, e vengono riscritte quando Octopus rifattura un mese (per esempio quando una lettura gas stimata viene sostituita da una reale): conta solo l'ultimo addebito di ogni mese. Sono il modo per avere nella Dashboard Energia il costo reale anche del gas e delle tariffe a fasce, ma con dettaglio mensile: nella vista giornaliera il mese compare tutto nel primo giorno. Per confrontare i mesi con l'anno precedente usa una card *Grafico statistiche* a barre con periodo *mese* e le due serie, quella fatturata e quella `_previous_year` (come nella dashboard bollette).

Le statistiche di ricarica riportano gli stessi dati della schermata *Analisi di ricarica* dell'app Octopus, a partire dal giorno in cui il dispositivo è stato collegato. Si possono mostrare con la card *Grafico statistiche*. Il risparmio è una stima: Octopus applica lo sconto in bolletta solo alla componente materia prima delle ricariche programmate dall'app e conteggia il minimo tra i kWh misurati dal dispositivo e quelli del contatore. L'API non fornisce né il costo delle sessioni né il risparmio. Cambiare lo sconto modifica solo il risparmio calcolato da quel momento in poi.

## Sviluppo locale

### Ambiente di sviluppo

Il modo più semplice è il dev container di VS Code: **Reopen in Container** avvia Home Assistant Core e il server MCP [ha-mcp](https://github.com/homeassistant-ai/ha-mcp) accanto al container di sviluppo, installa le dipendenze ed esegue `scripts/dev-bootstrap`.

Senza VS Code:

```bash
# Avvia Home Assistant (http://localhost:8123) e ha-mcp (http://localhost:8086)
docker compose up -d

# Solo al primo avvio: crea l'utente di sviluppo e il token per ha-mcp
uv run --with aiohttp scripts/dev-bootstrap

# Segui i log del container
docker compose logs -f homeassistant
```

L'integrazione è montata in sola lettura: dopo una modifica al codice riavvia Home Assistant (`docker compose restart homeassistant`). Credenziali di sviluppo, token e URL di ha-mcp sono in `config/.dev/` (escluso da git).

### Test automatici

La suite di test usa `pytest` e `pytest-asyncio` e non richiede una installazione di Home Assistant (tutte le dipendenze HA vengono simulate tramite stub). I test della dashboard bollette (`tests/js`) sono in JavaScript: `pytest` li lancia se trova `node`, altrimenti li salta.

```bash
# Installa le dipendenze di test
pip install -r requirements_test.txt

# Esegui tutti i test
python -m pytest tests/

# Con output verboso
python -m pytest tests/ -v

# Solo un file di test
python -m pytest tests/test_api_client.py -v
```

I test coprono:

| File | Cosa testa |
| --- | --- |
| `tests/test_api_client.py` | Client GraphQL: autenticazione, token management, fetch dati, mutazioni |
| `tests/test_sensor.py` | Logica sensori: dispatch window, arrotondamenti letture, sensor states |
| `tests/test_switch.py` | Switch: available, is_on (pending/timeout), turn_on/off, coordinator update, boost charge |
| `tests/test_binary_sensor.py` | Binary sensor: finestre attive/future/passate, proprietà available (tutti i rami) |
| `tests/test_coordinator.py` | Coordinator: fetch dati, retry tariffe pubbliche, gestione errori |
| `tests/test_data_processor.py` | Elaborazione pura dei dati account (dict in ingresso, nessun client): ledger, punti di prelievo, prodotti dei contratti, dispatch, assenza di tariffa attiva, scadenze contratto, dispositivi, letture |

### Lint e formattazione

```bash
# Formatta e corregge automaticamente (ruff format + ruff check --fix)
bash scripts/lint
```

## Risoluzione problemi

- Verifica **Strumenti per sviluppatori → Log** per messaggi di errore o avviso.
- Imposta `LOG_API_RESPONSES` o `LOG_TOKEN_RESPONSES` su `True` in `custom_components/octopus_energy_it/const.py` per log estesi (solo per debug temporaneo). **Attenzione:** questi log contengono le risposte complete di Octopus (numero cliente, POD/PDR, indirizzo, saldi): non pubblicarli così come sono.
- Nei log normali numero cliente, POD e PDR compaiono mascherati (solo le ultime 4 cifre). Prima di allegare un log a una segnalazione pubblica controlla comunque che non contenga dati personali; per le segnalazioni è preferibile il file di **diagnostica** dell'integrazione (Impostazioni → Dispositivi e servizi → Octopus Energy Italy → Scarica diagnostica), che è già oscurato.
- Se non compaiono entità, assicurati che almeno un POD o PDR sia attivo nell'area clienti Octopus Energy.
- Se le entità degli switch risultano non disponibili dopo un aggiornamento, eliminale dall'**Entity Registry** (filtro "non disponibili") — i nuovi ID includono `<device_id>` per supportare più dispositivi per account.
- **Database cresciuto con una versione precedente alla 1.4.0.** Fino alla 1.3.0 i sensori **Prodotto elettrico** e **Prodotto gas** (attributo `terms_url`, un link firmato di nuovo a ogni lettura), il sensore **Stato ricarica EV** (attributo `last_synced_at`) e, in misura minore, le tariffe pubbliche facevano salvare al recorder una nuova copia degli attributi a ogni aggiornamento. Dalla 1.4.0 non succede più e le righe vecchie escono da sole con la conservazione del recorder (10 giorni se non l'hai cambiata). Per toglierle subito, in **Strumenti per sviluppatori → Azioni** (gli ID delle entità dipendono da quando e in che lingua è stata installata l'integrazione: usa quelli che vedi nella tua installazione):

  ```yaml
  action: recorder.purge_entities
  target:
    entity_id:
      - sensor.octopus_<account>_electricity_product
      - sensor.octopus_<account>_gas_product
      - sensor.octopus_<account>_ev_charge_status
  data:
    keep_days: 0
  ```

  poi, per restituire lo spazio al disco:

  ```yaml
  action: recorder.purge
  data:
    repack: true
  ```

  Si cancella solo lo storico di quelle entità: i sensori continuano a funzionare e le statistiche di lungo periodo non vengono toccate. Il repack riscrive il file del database: su un database grande richiede tempo e spazio libero su disco pari circa alla sua dimensione.
