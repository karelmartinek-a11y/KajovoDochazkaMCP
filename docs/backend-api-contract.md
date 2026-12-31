# Aktivní API kontrakt

Backend používá namespace `/api/v1/` a je jedinou autoritou časových výpočtů.

## Chybové odpovědi

Všechna neintegrační API selhání používají jedinou obálku
`{"error":{"code":"…","message":"…","details":…,"request_id":"…"}}`; `details` je
volitelné a interní výjimky se do odpovědi nepromítají. Integrační namespace zachovává
svou samostatnou verzovanou obálku.

## Úvazek

`employment_type` má jednu z hodnot `WORK_CONTRACT`, `DPP_DPC`, `TASK_SHIFT_BASED` nebo `EXTERNAL_HOURLY`. Profil konkrétního úvazku obsahuje `workload_fraction` a přepínače `total_hours_enabled`, `automatic_breaks_enabled`, `afternoon_hours_enabled`, `afternoon_start_minutes`, `night_hours_enabled`, `weekend_hours_enabled` a `public_holiday_hours_enabled`.

- `WORK_CONTRACT`: celková a noční metrika jsou povinné; odpolední, víkendová a sváteční jsou volitelné.
- `DPP_DPC` a `EXTERNAL_HOURLY`: celková i všechny zvláštní metriky jsou volitelné.
- `TASK_SHIFT_BASED`: žádná hodinová metrika není aktivní.

Profil patří konkrétnímu `Employment` a jeho změna se retroaktivně projeví ve všech obdobích. Měsíční výběr vyžaduje aktivního uživatele a platnost úvazku podle `start_date`/`end_date` s překryvem se zvoleným měsícem; aktivita úvazku se neřídí samostatným příznakem. Zaměstnanecký výběr poskytuje `GET /api/v1/attendance/employments?year=...&month=...`.

## Docházkové eventy

Zaměstnanecké endpointy jsou `POST /api/v1/attendance/events` a `PUT`/`DELETE /api/v1/attendance/events/{event_id}`. Administrace používá `GET /api/v1/admin/attendance/month` pro měsíční docházkové listy a `POST`, `PUT` a `DELETE /api/v1/admin/attendance/events...` pro správu průchodů. `employment_id` existujícího průchodu je neměnné; backend ověřuje vlastnictví, unikátní chronologický čas, budoucí čas, období a zámek. Volitelné `paired_occurred_at` atomicky vloží dvě hranice uzavřeného intervalu; volitelný query parametr `paired_event_id` u `DELETE` atomicky odstraní sousední pracovní interval nebo fyzickou pauzu. Stejný kontrakt používají adminské a integrační eventové endpointy.

```json
{
  "employment_id": 123,
  "occurred_at": "2026-07-31T18:00:00+02:00"
}
```

Eventy jsou neutrální chronologické časy bez směrového typu. Výpočet je vždy omezený na jeden lokální kalendářní den; poslední lichý čas se nezapočítá a následující den začne nové párování. Mutace odmítne uzavřený pár přes půlnoc a průchod překrývající den s celodenní nepřítomností.

Den měsíční odpovědi obsahuje také `planned_arrival_time`, `planned_departure_time`, `planned_status`, denní stavy a kompletní denní metriky. Oba měsíční zámky jsou na kořeni odpovědi jako `attendance_locked` a `shift_plan_locked`. Celodenní stavy `HOLIDAY`, `SICKNESS`, `OFF` a `PARAGRAPH` zapisuje sjednocený `PUT /api/v1/attendance/day-status`; potvrzená změna fyzicky odstraní konfliktní docházku nebo plán.

Potvrzený `POST /api/v1/admin/attendance/breaks` přijímá jeden `employment_id`, rok a měsíc. Idempotentně doplní chybějící dvojice časových hranic fyzických pauz do uzavřených intervalů, respektuje existující ruční pauzy a neimplementuje hromadné undo.

## Časové metriky

Denní a měsíční odpovědi používají sady `worked` a `planned` s klíči `total`, `afternoon`, `night`, `weekend` a `public_holiday`. Každá aktivní hodnota má tvar:

```json
{"minutes": 450, "tenths": 75, "hours": 7.5, "clock": "7:30"}
```

Neaktivní metrika je `null`. `clock` je backendem formátovaný údaj pro zobrazení v `H:mm`, zatímco `minutes`, `tenths` a `hours` zůstávají strojově čitelné hodnoty. Aktivní hodinová metrika v měsíci bez zdrojových faktů má backendovou nulovou hodnotu, aby prázdný měsíc zachoval stejný vizuální kontrakt jako před eventovou migrací. `display_metrics` je seřazený backendový seznam jedině viditelných intervalových sloupců pro aktuální profil konkrétního úvazku. Denní desetiny používají matematické half-up zaokrouhlení `floor((minuty + 3) / 6)`; měsíční hodnoty jsou součtem denních desetin. Celodenní `HOLIDAY`, `SICKNESS` a `PARAGRAPH` navíc dodávají samostatný `status_metrics` kredit 480 minut (8:00) na hodinovém úvazku; `OFF` a `TASK_SHIFT_BASED` kredit nemají. `status_metrics` je součástí denního i měsíčního attendance/shift-plan DTO a nesmí se směšovat s `worked` nebo `planned`. `EmploymentDailyTimeMetric` je provozní cache synchronizovaná po změnách, ale čtecí endpointy a reporty vždy počítají z aktuálních zdrojových faktů, aby stale cache nemohla změnit součty. Frontend, tisk, CSV, ZIP a PDF čísla ani kategorie neodvozují a hodnoty pouze lokalizují.

Výpočet metrik používá aktuální chronologicky seřazené časy a páruje je od prvního času každého lokálního dne. Lichý poslední čas zůstane neúplný a nikdy se nepáruje s jiným dnem. Plán směny musí mít konec později než začátek ve stejném dni, jinak jej backend odmítne. DTO, frontend, reporty ani exporty nemají přeshraniční pole. Všechny mutace eventů, plánů a stavů jednoho úvazku se serializují řádkovým databázovým zámkem; po jeho získání se pod zámkem vlastníka znovu ověří aktivita úvazku i uživatele.

## Adminský tisk docházky

`/admin/tisky/preview?type=attendance` vykresluje pro každý vybraný `employment_id` a měsíc jednu A4 stránku vždy na šířku podle osmi-průchodové předlohy; nejvýše osm průchodů se zobrazí v osmi chronologických sloupcích a devátý nebo další průchod vyvolá kapacitní chybu. Náhled i browserové uložení do PDF používají stejnou DOM kompozici: jméno zaměstnance bez popisku, titul pouze s měsícem a rokem, identifikační mřížku pouze s typem úvazku, platností úvazku a názvem úvazku, jeden řádek na kalendářní den, chronologické časové sloupce `PRŮCHOD` a pevnou masku pěti intervalových metrik v pořadí backendového kontraktu. Neaktivní metriky jsou v masce výslovně označené jako nerelevantní, nikoli skryté. Spodní souhrn obsahuje stejnou pevnou masku, relevantní statusové kredity a měsíční plán z pole `planned` dodaného backendem; chybějící backendová hodnota zůstává `—`, nikoli falešná nula. Podpisová pole se netisknou; zápatí obsahuje lokalizovaný text KájovoDagmar a čas generování. Frontend ani tisk žádnou hodnotu nedopočítává a nedostupné údaje se nevymýšlejí.

### Osobní historie docházkových změn

Podepsané `GET /cml-web/api/personal-activity` vrací historii skutečně potvrzených webových změn aktuálního CML účtu. Potvrzení vzniká v transakci se zápisem průchodu, časového intervalu, stavu dne nebo vložených přestávek. Platný podpis a aktuální nativní přístup se ověřují při každém čtení.

Výpis obsahuje pouze sekvenci, datum potvrzení, druh operace a stav. Neobsahuje zaměstnance, čas směny, úvazek ani nastavenou docházkovou hodnotu. Volitelný kurzor `cursor` pokračuje v témže účtu. Starší docházkové položky bez potvrzeného aktéra a změny z jiných vstupů se zpětně nepřiřazují.

## Nástroje MCP pro web KájovoDocházka

Veřejný Streamable HTTP endpoint `https://dagmar.hcasc.cz/mcp` má pro vlastníka
15 nástrojů s OAuth `attendance:read` a 31 při schválení `attendance:manage`.
Podepsaný `/cml-web/mcp` respektuje aktuální CML roli. Člen má 15 nástrojů
s omezením na přidělené úvazky a čtení sdíleného plánu podle členství.
Členská sada zahrnuje vlastní editace. Veřejná čtecí sada zahrnuje správcovská
čtení. Kontrola oprávnění probíhá při výpisu i provedení.

| Funkce | Nástroje |
|---|---|
| Úvazky, měsíční i denní docházka a vlastní historie | `attendance_employments_list`, `attendance_month_get`, `attendance_sheet_get`, `attendance_activity_list` |
| Úprava průchodů a stavů | `attendance_event_create`, `attendance_event_update`, `attendance_event_delete`, `attendance_day_status_set` |
| Osobní plán, čas směny a nepřítomnost | `shift_plan_month_get`, `shift_plan_update`, `shift_plan_day_status_set` |
| Skupinový plán | `shift_groups_list`, `shift_group_month_get` |
| Přehled správce a dokumentace integračních rozhraní | `attendance_overview_get`, `attendance_integration_guide` |
| Správa skupin | `employment_group_get`, `employment_group_create`, `employment_group_update`, `employment_group_rename`, `employment_group_members_set`, `employment_group_delete` |
| Uložený výběr plánu | `shift_plan_selection_get`, `shift_plan_selection_set` |
| Zámky, pauzy a hromadné vyplnění | `attendance_month_lock_set`, `attendance_breaks_add`, `attendance_batch_fill` |
| Náhled detailu, souhrnu a plánu, PDF, CSV a ZIP | `attendance_print_preview`, `attendance_print_export`, `shift_plan_export`, `attendance_report_export` |
| Potvrzení změny | `attendance_operation_get` |

Při změně uchovej UUIDv4 `operation_id`. Po výpadku ověř účtenku nebo opakuj
stejný požadavek s původním ID. Změna obsahu pod stejným ID je konflikt.
Hromadné vyplnění přijímá nejvýše 62 dvojic úvazku a dne z jednoho měsíce,
každou s vlastním ID. Vyplní pouze prázdné dny. U každé položky rozlišuje
potvrzení transakce a shodu při následném čtení. Úspěšné dny zůstávají uložené
i při konfliktu jiného dne. Doplnění pauz vyžaduje `confirmed=true`.

Úprava názvu a členů skupiny používá jednu transakci. V MCP i při
`PUT /api/v1/admin/employment-groups/{group_id}` posílej `name`, `employment_ids`,
`expected_name` a `expected_membership_version` z posledního čtení skupiny.
Při konfliktu obnov členství včetně úvazků mimo zobrazený měsíc. Původní
samostatná změna názvu zůstává dostupná. Výběr plánu přijímá také prázdné pole.

Detail listuj pomocí `next_after_day`. Náhled vrací `overflow_days` za celý
měsíc i na první stránce. Serverová PDF podporují cs, en, sk a de. Export vrací
odkaz pro stejného uživatele s platností 10 minut, velikost souboru a SHA-256.
CSV zachová všechny průchody, jména a názvy s úvodním znakem vzorce zapisuje
jako text. ZIP rozlišuje shodná jména souborů pomocí ID úvazku.

### E-mailové připomínky

Podepsaný vstup `/cml-web/api/attendance-email/mcp` vyžaduje `attendance-email/1`.
Oblast `settings` zpřístupňuje `attendance_email_templates_get` a
`attendance_email_template_set`. Oblasti `self` a `users` poskytují
`attendance_email_preference_get` a `attendance_email_preference_set`.
Cílový účet stanovuje podpis CML. Zápis předává aktuální revizi a ID operace.
Samoobsluha nemůže změnit povinný režim. Po výpadku zopakuj stejný požadavek
a ověř aktuální revizi čtením ve stejné oblasti.

Místní ovládání zobrazení, navigace, jazyk prohlížeče, systémový dialog tisku
a udělení OAuth souhlasu zůstávají v rukou uživatele. Správa účtů a oprávnění
patří centrálnímu CML. Docházkový souhlas k těmto úkonům neopravňuje.
