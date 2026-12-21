"""
Fantasy Hockey CSV feed.

Nolasa NHL statistiku un kalendāru un uzraksta CSV failus mapē docs/,
ko GitHub Pages publicē kā https://<lietotajs>.github.io/<repo>/<fails>.csv

Faili:
  skaters.csv    - laukuma spēlētāji: sezona + pēdējās 7/14/30 dienas
  goalies.csv    - vārtsargi: sezona + pēdējās 14 dienas
  schedule.csv   - spēles 3 fantasy nedēļām (P-Sv), ar "light day" atzīmi
  team_weeks.csv - katrai komandai: spēles nedēļā, spēles vieglajās dienās, back-to-back
  advanced.csv   - padziļinātā statistika (no repozitorija nhl-stats: sezonas/fantasy_advanced.csv):
                   /60 rādītāji (Shots, iCF, iFF, ixG, iSCF, iHDCF), on-ice 5v5 (CF, xGF, SCF, HDCF, %, PDO),
                   ESPN % rostered un traumu statuss – sezona (s_), 30 dienas (l30_), 14 dienas (l14_)
  meta.csv       - atjaunošanas laiks un sezona

Palaišana:  python fantasy_feed.py            (vajag: pip install requests)
"""

import csv
import sys
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

STATS_API = "https://api.nhle.com/stats/rest/en"
WEB_API = "https://api-web.nhle.com/v1"
ADVANCED_URL = "https://raw.githubusercontent.com/barakarmy/nhl-stats/main/sezonas/fantasy_advanced.csv"
OUT_DIR = Path(__file__).resolve().parent / "docs"

WINDOWS = [7, 14, 30]          # dienu logi "formai"
GOALIE_WINDOW = 14
WEEKS_AHEAD = 3                # cik fantasy nedēļas kalendārā (ieskaitot šo)
LIGHT_DAY_MAX_GAMES = 7        # diena ar <= 7 spēlēm = "light day" (off-night)
PAGE = 100

session = requests.Session()
session.headers["User-Agent"] = "fantasy-hockey-feed/1.0"


# ------------------------------------------------------------------ API palīgi
def get_json(url, params=None, tries=4):
    for i in range(tries):
        try:
            r = session.get(url, params=params, timeout=30)
            r.raise_for_status()
            return r.json()
        except requests.HTTPError as e:
            kods = e.response.status_code if e.response is not None else 0
            if 400 <= kods < 500 and kods != 429:              # pieprasījuma kļūda – atkārtot nav jēgas
                teksts = (e.response.text or "")[:300].replace("\n", " ")
                print(f"  ! {kods} {url.rsplit('/', 2)[-2:]} – atbilde: {teksts}")
                raise
            if i == tries - 1:
                raise
            wait = 3 * (i + 1)
            print(f"  ! {e} - mēģinu vēlreiz pēc {wait}s")
            time.sleep(wait)
        except requests.RequestException as e:
            if i == tries - 1:
                raise
            wait = 3 * (i + 1)
            print(f"  ! {e} - mēģinu vēlreiz pēc {wait}s")
            time.sleep(wait)


# NHL stats API reizēm maina, kādus parametrus pieņem (21.12.2026: 400 Bad Request ar JSON "sort").
# Tāpēc – vairāki varianti pēc kārtas; pirmais, kas strādā, tiek izmantots.
SORT_VARIANTS = [
    ("sort JSON", {"sort": '[{"property":"playerId","direction":"ASC"}]'}),
    ("sort=playerId", {"sort": "playerId"}),
    ("bez sort, viss vienā pieprasījumā", {"limit": -1}),
    ("bez sort, pa lapām", {}),
]


def _stats_pages(report, cayenne, aggregate, extra):
    rows, start = [], 0
    while True:
        params = {"isAggregate": str(aggregate).lower(), "isGame": "false",
                  "start": start, "limit": PAGE, "cayenneExp": cayenne}
        params.update(extra)
        j = get_json(f"{STATS_API}/{report}", params)
        data = j.get("data", [])
        rows += data
        if params["limit"] == -1:
            return rows
        start += PAGE
        if not data or start >= j.get("total", 0):
            return rows


def stats_report(report, cayenne, aggregate):
    """Nolasa visu atskaiti (NHL stats API dod max ~100 rindas vienā pieprasījumā). Ja API neņem kādu parametru (400) –
    mēģina nākamo variantu."""
    kluda = None
    for nos, extra in SORT_VARIANTS:
        try:
            rows = _stats_pages(report, cayenne, aggregate, extra)
            if nos != SORT_VARIANTS[0][0]:
                print(f"  {report}: strādā variants '{nos}' ({len(rows)} rindas)")
            return list(by_player(rows).values())                # bez dublikātiem (lapas bez kārtošanas)
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 400:
                kluda = e
                if "Unsupported request" in (e.response.text or ""):    # filtra, nevis kārtošanas problēma
                    break
                continue
            raise
    raise kluda


def season_filter(season_id):
    return f"gameTypeId=2 and seasonId={season_id}"


def season_range(season_id):
    return f"gameTypeId=2 and seasonId<={season_id} and seasonId>={season_id}"


def season_report(report, season_id, today):
    """Sezonas atskaite. 21.12.2026 NHL stats API sāka atbildēt "Unsupported request (SEASON)" uz seasonId=…,
    tāpēc – vairāki filtri pēc kārtas; pēdējais – visas sezonas spēles pēc datuma (summa pa visām komandām)."""
    sak = date(int(str(season_id)[:4]), 9, 1).isoformat()
    vakar = (today - timedelta(days=1)).isoformat()
    varianti = [
        ("seasonId<= un >=", season_range(season_id), False),
        ("seasonId=", season_filter(season_id), False),
        ("pēc datuma", f'gameTypeId=2 and gameDate>="{sak}" and gameDate<="{vakar}"', True),
    ]
    kluda = None
    for nos, cay, agg in varianti:
        try:
            rows = stats_report(report, cay, aggregate=agg)
            if nos != varianti[0][0]:
                print(f"  {report}: sezona ar filtru '{nos}' ({len(rows)} rindas)")
            return rows
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 400:
                kluda = e
                continue
            raise
    raise kluda


# Summējamie lauki, ja logu (7/14/30 dienas) nākas saskaitīt pašiem no spēļu rindām (isGame=true)
_SUM_SK = ["gamesPlayed", "goals", "assists", "points", "plusMinus", "penaltyMinutes", "ppPoints", "shPoints", "gameWinningGoals",
           "shots", "hits", "blockedShots", "takeaways", "giveaways", "timeOnIce"]
_SUM_G = ["gamesPlayed", "gamesStarted", "wins", "losses", "otLosses", "goalsAgainst", "saves", "shotsAgainst", "shutouts", "timeOnIce"]
_SPELES = {}                                  # (report, season) -> spēļu rindas (kešs vienai palaišanai)


def _speles(report, season_id):
    """Spēļu rindas (spēlētājs × spēle) – jaunākās vispirms, tikai pēdējās ~LOGU_DIENAS dienas.
    (21.12.2026) API: bez "sort" → "Unsupported request (PARAM)"; atdod ne vairāk kā 10000 rindu (total=10000) – tāpēc no jaunākās
    uz vecāko un apstājas, kad sasniegts vecākais vajadzīgais datums. gameTypeId filtru spēļu rindām API neievēro – regulārās
    sezonas spēles atlasa pēc gameId (2026 02 xxxx)."""
    k = (report, season_id)
    if k not in _SPELES:
        print(f"  {report}: ielasu spēļu rindas (jaunākās vispirms)...")
        robeza = (datetime.now(timezone.utc).date() - timedelta(days=max(WINDOWS + [GOALIE_WINDOW]) + 2)).isoformat()
        kart = ['[{"property":"gameDate","direction":"DESC"},{"property":"playerId","direction":"ASC"}]',
                '[{"property":"gameId","direction":"DESC"},{"property":"playerId","direction":"ASC"}]']
        kluda = None
        for srt in kart:
            rows, start = [], 0
            try:
                while True:
                    j = get_json(f"{STATS_API}/{report}", {"isAggregate": "false", "isGame": "true", "start": start, "limit": PAGE,
                                                            "cayenneExp": season_range(season_id), "sort": srt})
                    data = j.get("data", [])
                    rows += data
                    start += PAGE
                    if start % 2000 == 0:
                        print(f"    … {start} rindas, līdz {min((str(r.get('gameDate'))[:10] for r in data), default='?')}")
                    vecakais = min((str(r.get("gameDate") or "9999")[:10] for r in data), default="0000")
                    if not data or start >= j.get("total", 0) or start >= 10000 or vecakais < robeza:
                        break
                kluda = None
                break
            except requests.HTTPError as e:
                kluda = e
                if e.response is not None and e.response.status_code == 400:
                    continue
                raise
        if kluda is not None:
            raise kluda
        tikai_rs = [r for r in rows if str(r.get("gameId") or "")[4:6] in ("02", "")]   # bez pirmssezonas / izslēgšanas spēlēm
        uniq = {(r.get("playerId"), r.get("gameId"), r.get("gameDate")): r for r in tikai_rs}
        print(f"  {report}: {len(uniq)} spēļu rindas no {min((str(r.get('gameDate'))[:10] for r in uniq.values()), default='?')}")
        _SPELES[k] = list(uniq.values())
    return _SPELES[k]


def _logs_no_spelem(report, season_id, d_from, d_to):
    """Saskaita logu pats: spēļu rindas datumu intervālā → summa pa spēlētāju (+ GAA, SV%, TOI/spēli)."""
    lauki = _SUM_G if report.startswith("goalie") else _SUM_SK
    agg = {}
    for r in _speles(report, season_id):
        dt = str(r.get("gameDate") or "")[:10]
        if not (d_from <= dt <= d_to):
            continue
        a = agg.setdefault(r["playerId"], {"playerId": r["playerId"]})
        gp1 = r.get("gamesPlayed")
        for f in lauki:
            v = r.get(f)
            if f == "gamesPlayed" and v is None:
                v = 1 if gp1 is None else gp1
            if isinstance(v, (int, float)):
                a[f] = a.get(f, 0) + v
        if "timeOnIce" not in r and r.get("timeOnIcePerGame") is not None:
            a["timeOnIce"] = a.get("timeOnIce", 0) + r["timeOnIcePerGame"]
    for a in agg.values():
        gp = a.get("gamesPlayed") or 0
        toi = a.get("timeOnIce") or 0
        a["timeOnIcePerGame"] = toi / gp if gp else 0
        if report.startswith("goalie"):
            a["goalsAgainstAverage"] = (a.get("goalsAgainst", 0) * 3600 / toi) if toi else None
            a["savePct"] = (a.get("saves", 0) / a["shotsAgainst"]) if a.get("shotsAgainst") else None
    return list(agg.values())


def window_report(report, days, today, season_id):
    """Pēdējo N dienu atskaite. 21.12.2026 API sāka atbildēt "Unsupported request (GAME_DATE)" – tad mēģina ar sezonu filtrā,
    ar laiku datumā un beigās saskaita pats no spēļu rindām."""
    d_from = (today - timedelta(days=days)).isoformat()
    d_to = (today - timedelta(days=1)).isoformat()
    sez = f"seasonId<={season_id} and seasonId>={season_id}"
    varianti = [
        ("gameDate", window_filter(days, today)),
        ("sezona + gameDate", f'gameTypeId=2 and {sez} and gameDate>="{d_from}" and gameDate<="{d_to}"'),
        ("sezona + gameDate ar laiku", f'gameTypeId=2 and {sez} and gameDate>="{d_from} 00:00:00" and gameDate<="{d_to} 23:59:59"'),
    ]
    for nos, cay in ([] if _SPELES.get("_bez_datuma") else varianti):
        try:
            rows = stats_report(report, cay, aggregate=True)
            if nos != varianti[0][0]:
                print(f"  {report} {days}d: strādā filtrs '{nos}' ({len(rows)} rindas)")
            return rows
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 400:
                if "(GAME_DATE)" in (e.response.text or ""):
                    _SPELES["_bez_datuma"] = True
                continue
            raise
    rows = _logs_no_spelem(report, season_id, d_from, d_to)
    print(f"  {report} {days}d: saskaitīts no spēļu rindām ({len(rows)} spēlētāji)")
    return rows


def window_filter(days, today):
    d_from = (today - timedelta(days=days)).isoformat()
    d_to = (today - timedelta(days=1)).isoformat()
    return f'gameTypeId=2 and gameDate>="{d_from}" and gameDate<="{d_to}"'


def by_player(rows):
    return {r["playerId"]: r for r in rows}


def num(v, nd=None):
    if v is None or v == "":
        return ""
    return round(v, nd) if nd is not None else v


def current_season(today):
    y = today.year if today.month >= 8 else today.year - 1
    return f"{y}{y + 1}"


def last_team(abbrevs):
    # mainīts spēlētājs: "TOR,MTL" -> pašreizējā komanda ir pēdējā
    return (abbrevs or "").split(",")[-1].strip()


# ------------------------------------------------------------------ spēlētāji
def build_skaters(season_id, today):
    print("Laukuma spēlētāji: sezona...")
    summ = by_player(season_report("skater/summary", season_id, today))
    real = by_player(season_report("skater/realtime", season_id, today))

    windows = {}
    for d in WINDOWS:
        print(f"Laukuma spēlētāji: pēdējās {d} dienas...")
        windows[d] = (by_player(window_report("skater/summary", d, today, season_id)),
                      by_player(window_report("skater/realtime", d, today, season_id)))

    out = []
    for pid, s in summ.items():
        rt = real.get(pid, {})
        row = {
            "player_id": pid,
            "name": s.get("skaterFullName"),
            "team": last_team(s.get("teamAbbrevs")),
            "pos": s.get("positionCode"),
            "gp": s.get("gamesPlayed"),
            "g": s.get("goals"), "a": s.get("assists"), "pts": s.get("points"),
            "pm": s.get("plusMinus"), "pim": s.get("penaltyMinutes"),
            "ppg": s.get("ppGoals"), "ppp": s.get("ppPoints"), "shp": s.get("shPoints"),
            "gwg": s.get("gameWinningGoals"), "sog": s.get("shots"),
            "hit": rt.get("hits", 0), "blk": rt.get("blockedShots", 0),
            "tk": rt.get("takeaways", 0), "gv": rt.get("giveaways", 0),
            "fo_pct": num(s.get("faceoffWinPct"), 3),
            "toi_min": num((s.get("timeOnIcePerGame") or 0) / 60, 2),
        }
        for d in WINDOWS:
            ws, wr = windows[d][0].get(pid, {}), windows[d][1].get(pid, {})
            p = f"l{d}_"
            row.update({
                p + "gp": ws.get("gamesPlayed", 0), p + "g": ws.get("goals", 0),
                p + "a": ws.get("assists", 0), p + "pts": ws.get("points", 0),
                p + "pm": ws.get("plusMinus", 0), p + "pim": ws.get("penaltyMinutes", 0),
                p + "ppp": ws.get("ppPoints", 0), p + "shp": ws.get("shPoints", 0),
                p + "gwg": ws.get("gameWinningGoals", 0),
                p + "sog": ws.get("shots", 0), p + "hit": wr.get("hits", 0),
                p + "blk": wr.get("blockedShots", 0),
                p + "toi_min": num((ws.get("timeOnIcePerGame") or 0) / 60, 2),
            })
        out.append(row)
    out.sort(key=lambda r: (-(r["pts"] or 0), r["name"] or ""))
    return out


def build_goalies(season_id, today):
    print("Vārtsargi...")
    season = by_player(season_report("goalie/summary", season_id, today))
    win = by_player(window_report("goalie/summary", GOALIE_WINDOW, today, season_id))
    out = []
    for pid, s in season.items():
        w = win.get(pid, {})
        p = f"l{GOALIE_WINDOW}_"
        out.append({
            "player_id": pid, "name": s.get("goalieFullName"),
            "team": last_team(s.get("teamAbbrevs")),
            "gp": s.get("gamesPlayed"), "gs": s.get("gamesStarted"),
            "w": s.get("wins"), "l": s.get("losses"), "otl": s.get("otLosses"),
            "ga": s.get("goalsAgainst"), "gaa": num(s.get("goalsAgainstAverage"), 2),
            "sv": s.get("saves"), "sa": s.get("shotsAgainst"),
            "sv_pct": num(s.get("savePct"), 3), "so": s.get("shutouts"),
            p + "gp": w.get("gamesPlayed", 0), p + "gs": w.get("gamesStarted", 0),
            p + "w": w.get("wins", 0), p + "l": w.get("losses", 0), p + "otl": w.get("otLosses", 0),
            p + "ga": w.get("goalsAgainst", 0), p + "sv": w.get("saves", 0),
            p + "sa": w.get("shotsAgainst", 0), p + "so": w.get("shutouts", 0),
            p + "gaa": num(w.get("goalsAgainstAverage"), 2), p + "sv_pct": num(w.get("savePct"), 3),
        })
    out.sort(key=lambda r: (-(r["w"] or 0), r["name"] or ""))
    return out


# ------------------------------------------------------------------ kalendārs
def build_schedule(today):
    print("Kalendārs...")
    monday = today - timedelta(days=today.weekday())
    games = []
    for k in range(WEEKS_AHEAD):
        wk = get_json(f"{WEB_API}/schedule/{(monday + timedelta(weeks=k)).isoformat()}")
        for day in wk.get("gameWeek", []):
            for g in day.get("games", []):
                if g.get("gameType") != 2:   # tikai regulārā sezona
                    continue
                games.append({
                    "date": day["date"], "game_id": g["id"],
                    "away": g["awayTeam"]["abbrev"], "home": g["homeTeam"]["abbrev"],
                    "start_utc": g.get("startTimeUTC", ""), "state": g.get("gameState", ""),
                })

    per_day = defaultdict(int)
    for g in games:
        per_day[g["date"]] += 1
    for g in games:
        d = date.fromisoformat(g["date"])
        g["weekday"] = d.strftime("%a")
        g["week_start"] = (d - timedelta(days=d.weekday())).isoformat()
        g["games_that_day"] = per_day[g["date"]]
        g["light_day"] = 1 if per_day[g["date"]] <= LIGHT_DAY_MAX_GAMES else 0
    games.sort(key=lambda g: (g["date"], g["start_utc"]))

    # komandu nedēļas
    teams = sorted({g["away"] for g in games} | {g["home"] for g in games})
    weeks = sorted({g["week_start"] for g in games} |
                   {(monday + timedelta(weeks=k)).isoformat() for k in range(WEEKS_AHEAD)})
    tw = []
    for t in teams:
        for ws in weeks:
            mine = [g for g in games if g["week_start"] == ws and t in (g["away"], g["home"])]
            dates = sorted(date.fromisoformat(g["date"]) for g in mine)
            b2b = sum(1 for a, b in zip(dates, dates[1:]) if (b - a).days == 1)
            tw.append({
                "team": t, "week_start": ws,
                "week_end": (date.fromisoformat(ws) + timedelta(days=6)).isoformat(),
                "games": len(mine), "light_day_games": sum(g["light_day"] for g in mine),
                "home_games": sum(1 for g in mine if g["home"] == t),
                "back_to_backs": b2b,
                "opponents": " ".join(("vs " + g["away"]) if g["home"] == t else ("@" + g["home"])
                                      for g in sorted(mine, key=lambda g: g["date"])),
            })
    cols = ["date", "weekday", "week_start", "game_id", "away", "home", "start_utc",
            "state", "games_that_day", "light_day"]
    return [{c: g[c] for c in cols} for g in games], tw


# ------------------------------------------------------------------ padziļinātā statistika (nhl-stats)
def copy_advanced():
    """Lejupielādē sezonas/fantasy_advanced.csv no nhl-stats un publicē kā docs/advanced.csv (bez izmaiņām)."""
    print("Padziļinātā statistika (nhl-stats)...")
    r = session.get(ADVANCED_URL, timeout=60)
    r.raise_for_status()
    teksts = r.content.decode("utf-8-sig")
    galvene = teksts.split("\n", 1)[0]
    if "player_id" not in galvene or teksts.count("\n") < 100:
        raise ValueError("advanced.csv izskatās nepilnīgs – vecais fails netiek pārrakstīts")
    path = OUT_DIR / "advanced.csv"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(teksts, encoding="utf-8")
    tmp.replace(path)
    print(f"  advanced.csv: {teksts.count(chr(10)) - 1} rindas")


# ------------------------------------------------------------------ rakstīšana
def write_csv(name, rows, fields=None):
    if not rows and not fields:
        print(f"  ! {name}: nav datu, fails netiek pārrakstīts")
        return
    fields = fields or list(rows[0].keys())
    path = OUT_DIR / name
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    tmp.replace(path)
    print(f"  {name}: {len(rows)} rindas")


def main():
    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / ".nojekyll").touch()
    today = datetime.now(timezone.utc).date()
    season_id = current_season(today)
    print(f"Sezona {season_id}, datums {today}")

    errors = []
    for name, fn in [("skaters.csv", lambda: build_skaters(season_id, today)),
                     ("goalies.csv", lambda: build_goalies(season_id, today))]:
        try:
            write_csv(name, fn())
        except Exception as e:  # viena faila kļūda neaptur pārējos
            errors.append(f"{name}: {e}")
    try:
        sched, team_weeks = build_schedule(today)
        write_csv("schedule.csv", sched)
        write_csv("team_weeks.csv", team_weeks)
    except Exception as e:
        errors.append(f"schedule: {e}")
    try:
        copy_advanced()
    except Exception as e:
        errors.append(f"advanced: {e}")

    write_csv("meta.csv", [{
        "updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "season": season_id, "status": "OK" if not errors else "PARTIAL",
    }])
    if errors:
        print("KĻŪDAS:\n  " + "\n  ".join(errors))
        sys.exit(1)
    print("Gatavs.")


if __name__ == "__main__":
    main()
