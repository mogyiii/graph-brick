# graphbrick

Rétegzett tudásgráf LLM-eknek, MCP szerveren keresztül.

A tudás kis, önálló **téglákban** (brick) tárolódik: egy fogalom, egy API, egy döntés, egy szabály.
A téglák típusos élekkel kapcsolódnak. A `builds_on` és a `part_of` élek körmentes „falat” alkotnak:
minden tégla az előfeltételeire épül. Így az AI nem fájlokat túr, hanem lekérdezi a témához
**minimálisan szükséges** téglákat, alulról felfelé sorba rendezve, egy karakterkereten belül.

```
get_context("auth flow")
  → TCP → HTTP → JWT, Sessions → Auth flow [TARGET]
```

## Eszközök (MCP tools)

| Eszköz | Mire jó |
|---|---|
| `get_context(topic, depth, max_chars)` | A fő lekérdezés: a téma és az előfeltételei, alapoktól felfelé. A teljes válasz a `max_chars` kereten belül marad. A kereten túli téglák csak azonosítóval szerepelnek. |
| `search(query)` | Kulcsszavas keresés (FTS5, ékezetfüggetlen, IDF-súlyozott). A találatok aszerint rangsorolódnak, hány kérdésszót fednek le, nem kell mindegyiknek egyeznie. Ékezetes (magyar) szavakra egyszerű magyar szótövezés is fut. |
| `get_brick(id)` | Egy tégla teljes tartalma a be- és kimenő éleivel. |
| `add_brick(...)` | Új tégla, vagy meglévő frissítése (azonos `id` esetén). Rögtön megadhatók a `builds_on` / `part_of` kapcsolatok. |
| `link` / `unlink` | Élek kezelése. Ciklust okozó strukturális élt a szerver elutasít. |
| `impact(id)` | Mely téglák épülnek erre közvetlenül vagy közvetve, vagyis mit kell újranézni, ha ez változik. |
| `overview()` | Méret, típusok, alaptéglák, címkék: gyors tájékozódás az AI-nak. |
| `list_bricks`, `check_stale`, `delete_brick` | Listázás, elavulás-ellenőrzés, törlés. |
| `usage_stats(days)` | A használati napló összesítése: hívások és válaszméretek eszközönként, a leggyakrabban és a soha ki nem adott téglák, valamint az eredmény nélküli lekérdezések (hiányzó tudás). |

**Nyelv: angol téglák, angol kulcsszavak.** A keresés lexikális: nem ismer szinonimát és nem fordít.
Ezért a szerver utasításai azt kérik az AI-tól, hogy a téglákat tömör, távirati stílusú angolsággal
írja, és angol kulcsszavakkal (szinonimákkal) keressen, bármilyen nyelven kérdez a felhasználó.
A Geldar-gráfon mérve (48 kérdés, `evals/retrieval.py`) az átfogalmazott kérdéseknél így a hit@1
0,38-ról 0,90-re, a recall@5 0,67-ről 0,98-ra nőtt a magyar téglákhoz és nyers kérdésekhez képest.

**Gyenge találat:** ha a legjobb tégla a kérdés súlyának kevesebb mint 35%-át fedi le, a `get_context`
`WEAK MATCH` figyelmeztetéssel kezdődik: a válasz valószínűleg nincs a gráfban, az AI ezt mondja ki,
ne találgasson. A Geldar-kérdéseken 3 nem lefedett kérdésből 2-t jelez, 45 lefedettből 1-et.

**Mérés:** `evals/retrieval.py --db ... --questions ...` kérdéssoron méri a keresést (hit@1,
recall@5, és hogy a `get_context` teljes szöveggel adja-e a releváns téglákat). Egy kérdéshez
`query` mezőben megadható az a keresőszöveg, amelyet egy LLM küldene.

**Éltípusok:** `builds_on`, `part_of`, `example_of`, `supersedes`, `contradicts`, `related`.

**Elavulásjelzés:** ha egy tégla `source` mezője helyi fájlra mutat (pl. `src/auth.py:40`),
a szerver eltárolja a fájl ujjlenyomatát. Ha a fájl később megváltozik, a `get_context`
`SOURCE CHANGED` jelzést tesz a téglára. Ha egy téglát egy másik `supersedes` éllel felvált,
`OUTDATED` jelzést kap.

**Mit kap teljes szöveggel a `get_context`:** először a célpont(ok), aztán az előfeltételek, közelség
és a témához való illeszkedés szerint rangsorolva. A hubok (amelyekre legalább 5 tégla épül, például
egy projekt-áttekintés) hátrébb kerülnek, mert szinte minden lekérdezés eléri őket.

**Használati napló:** a szerver minden eszközhívást a `usage_log` táblába ír (eszköz, paraméterek,
válaszméret, kiadott téglák). Kikapcsolás: `GRAPHBRICK_LOG=0`. Kiértékelés: `usage_stats`.

## Telepítés

Kell hozzá a [uv](https://docs.astral.sh/uv/).

```powershell
cd D:\Projects\graphbrick
uv sync
uv run pytest
```

## Bekötés Claude Code-ba

Projektenként külön adatbázissal (a parancsot a projekt mappájában futtasd):

```powershell
claude mcp add graphbrick -e GRAPHBRICK_DB=.graphbrick/graphbrick.db -- uv --directory D:/Projects/graphbrick run graphbrick
```

A relatív `GRAPHBRICK_DB` útvonal a szerver indítási mappájához képest értendő. A `source`
útvonalak az adatbázis mappájához képest oldódnak fel, ez a `GRAPHBRICK_ROOT` változóval felülírható.

## Elavult téglák jelzése munkamenet elején

A `graphbrick-stale` parancs Claude Code SessionStart hookként futtatható. Ha egy tégla
forrásfájlja megváltozott vagy eltűnt, a listát a munkamenet elején Claude kontextusába teszi,
azzal az utasítással, hogy ellenőrizze és javítsa (vagy erősítse meg) a téglát. Ha nincs elavult
tégla, semmit nem ír ki; hiba esetén is csendben 0-val lép ki, sosem akasztja meg a munkamenetet.

A projekt `.claude/settings.json` fájljába:

```json
{
  "hooks": {
    "SessionStart": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "uv --directory D:/Projects/graphbrick run graphbrick-stale --db D:/Projects/sajat-projekt/.graphbrick/graphbrick.db --root D:/Projects/sajat-projekt",
            "timeout": 30
          }
        ]
      }
    ]
  }
}
```

A `--db` és `--root` helyett a `GRAPHBRICK_DB` és `GRAPHBRICK_ROOT` változók is használhatók.

## Bekötés Claude Desktopba (vagy más MCP kliensbe)

`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "graphbrick": {
      "command": "uv",
      "args": ["--directory", "D:/Projects/graphbrick", "run", "graphbrick"],
      "env": {
        "GRAPHBRICK_DB": "D:/Projects/graphbrick/data/graphbrick.db",
        "GRAPHBRICK_ROOT": "D:/Projects/sajat-projekt"
      }
    }
  }
}
```

## Kipróbálás MCP Inspectorral

```powershell
npx @modelcontextprotocol/inspector uv --directory D:/Projects/graphbrick run graphbrick
```

## Felépítés

- `src/graphbrick/store.py`: a gráflogika (SQLite, rekurzív CTE-k, FTS5). MCP nélkül is használható.
- `src/graphbrick/server.py`: vékony MCP réteg (`mcp` SDK 2.x, MCPServer) és az AI-nak szóló használati utasítás.
- `tests/`: pytest tesztek.

## Ötletek a folytatáshoz

- Token-mérés: ugyanazok a feladatok graphbrickkel és nélküle.
- Vektoros keresés a belépési pont megtalálására (hibrid keresés).
- Importáló: Markdown dokumentációból téglajavaslatok, emberi jóváhagyással.
