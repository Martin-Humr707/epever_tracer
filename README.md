# Epever Tracer / Inverter pro Home Assistant

Neoficiální integrace pro solární regulátory Epever Tracer AN (5420AN, 8420AN) a měniče IPower (IP5000-42-Plus) přes bránu Modbus TCP→RTU, např. EPEVER TCP306.

Projekt nesouvisí s firmou EPEVER. Název a logo patří jejich vlastníkovi.

## Instalace přes HACS

1. V Home Assistantu otevři **HACS**, vpravo nahoře tři tečky → **Vlastní repozitáře**.
2. Vlož `https://github.com/Martin-Humr707/epever_tracer`, typ **Integrace**, a potvrď.
3. Najdi v HACS **Epever Tracer / Inverter**, stáhni ji a restartuj Home Assistant.
4. **Nastavení → Zařízení a služby → Přidat integraci → Epever Tracer**.

## Než přidáš zařízení

- **Umístění** je součástí názvu všech entit a společně s Modbus ID určuje jejich identitu. Později ho nejde změnit. Použij krátký název bez diakritiky, např. `garaz`.
- Každé zařízení na sběrnici musí mít vlastní Modbus ID.
- Pokud bránu používá víc klientů, nech zapnuté **Nové TCP spojení pro každou transakci**.

## Po přidání regulátoru

1. Zapni přepínač **Write enabled**.
2. Stiskni tlačítko **Sync Device Clock**. Podle hodin regulátoru se nulují denní, měsíční a roční počítadla.
3. **Write enabled** zase vypni. Bez něj integrace do zařízení nic nezapíše.

Do panelu Energie patří jen celkové počítadlo **Generated Energy Total**.

## Diagnostika sběrnice

Integrace si v paměti drží záznam komunikace s bránou: počty dotazů, chyb a dobu odezvy každého zařízení a posledních 50 chyb i s dotazy, které jim předcházely.

Stáhneš ho v **Nastavení → Zařízení a služby → Epever Tracer**, u libovolného zařízení tři tečky → **Stáhnout diagnostiku**. Soubor obsahuje všechna zařízení na stejné bráně, bez IP adresy. Po restartu Home Assistantu začíná záznam znovu.

## Podrobný log

Do `configuration.yaml` na nejvyšší úroveň (mimo ostatní sekce):

```yaml
logger:
  default: warning
  logs:
    custom_components.epever_tracer: debug
```

## Dashboardy

Ukázky pro Lovelace jsou ve složce `dashboards`. Názvy entit v nich odpovídají umístěním garaz, kompost a pergola.

## Licence

MIT
