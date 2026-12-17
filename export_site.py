#!/usr/bin/env python3
"""Export the full static site: walk-forward predictions for every game
of weeks 1-18, with final scores + hit/miss for completed games.

Output: docs/index.html (self-contained, served by GitHub Pages).

FLAG FREEZE (Dec 15, 2026 audit fix): a game's fair line, book line and
edge flag are frozen as first delivered. Once a game is final, export
never recomputes its prediction (the old code recomputed done games
with injuries OFF, silently flipping QB-injury-driven preview flags —
Week 14 preview flags went 6-2 delivered but graded 3-4 in the file).
Historical rows already on disk are preserved verbatim except for the
final score; only upcoming games are re-predicted. Pushes and ties are
recorded, never dropped. Edge lines are stored from the pick's
perspective. Totals edge flags stay OFF (season O/U ~49%, not bettable;
the old "38%" figure was an Oct 18 snapshot, retired Dec 15).
"""
import copy
import json
import os
from datetime import datetime, timezone

from fetch import all_games, player_tds
from model import SeasonData, predict, SEASON
from odds import book_lines, key_numbers_crossed, normalize_provider, pick_line, check_pick_line
from turnovers import turnover_margins, luck_flag
from ratings import adjusted_scoring
from epa import team_epa

BASE = os.path.dirname(os.path.abspath(__file__))


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_week_file(path):
    """Week files are {week, exported_at, flags_as_of, games:[...]};
    older exports were a bare list. Accept both."""
    d = json.load(open(path))
    if isinstance(d, dict):
        return d.get("games", []), d
    return d, {}


def grade_record(weeks):
    """Grade SU/ATS/O-U + flagged edges from week rows.

    weeks: {week_str: [row,...]}. Ties and pushes are recorded.
    Edge `line` is from the pick's perspective (negative = pick favored).
    """
    rec = {"su_w": 0, "su_l": 0, "su_t": 0,
           "ats_w": 0, "ats_l": 0, "ats_p": 0,
           "ou_w": 0, "ou_l": 0, "ou_p": 0,
           "excluded_no_line": 0, "excluded_no_edge": 0,
           "excluded_no_total_lean": 0,
           "by_week": [], "edges": [],
           "edges_basis": ("Flagged edges as frozen at delivery "
                           "(pre-Dec-15 rows are a retroactive re-grade; "
                           "see manifest notes). Pushes shown.")}
    for week in sorted(weeks.keys(), key=int):
        w = {"su_w": 0, "su_l": 0, "su_t": 0, "ats_w": 0, "ats_l": 0,
             "ats_p": 0, "ou_w": 0, "ou_l": 0, "ou_p": 0}
        for r in weeks[week]:
            if not (r["done"] and r.get("winner")):
                continue
            if r["winner"] == "tie":
                rec["su_t"] += 1; w["su_t"] += 1
            elif (r["winner"] == "home") == (r["p_home"] > 0.5):
                rec["su_w"] += 1; w["su_w"] += 1
            else:
                rec["su_l"] += 1; w["su_l"] += 1
            b = r.get("book")
            if not b or b.get("spread") is None or r.get("as") is None:
                rec["excluded_no_line"] += 1
                continue
            edge_s = r["fair_spread"] + b["spread"]
            act_s = (r["hs"] - r["as"]) + b["spread"]
            pick_home = edge_s > 0
            if act_s == 0:
                rec["ats_p"] += 1; w["ats_p"] += 1
                ats = "P"
            elif edge_s == 0:
                rec["excluded_no_edge"] += 1
                ats = None
            elif (edge_s > 0) == (act_s > 0):
                rec["ats_w"] += 1; w["ats_w"] += 1
                ats = "W"
            else:
                rec["ats_l"] += 1; w["ats_l"] += 1
                ats = "L"
            if ats and (b.get("flag_spread") or b.get("strong_spread")):
                line = pick_line(b["spread"], pick_home)
                assert check_pick_line(line, pick_home, b.get("fav")), \
                    f"pick-line sign vs fav mismatch: {r['away']}@{r['home']}"
                rec["edges"].append({
                    "game": f"{r['away']} @ {r['home']}",
                    "week": int(week),
                    "pick": r["home"] if pick_home else r["away"],
                    "line": line,
                    "edge_pts": round(abs(edge_s), 1),
                    "result": ats,
                })
            if b.get("total") is not None:
                tot = r["as"] + r["hs"]
                if tot == b["total"]:
                    rec["ou_p"] += 1; w["ou_p"] += 1
                elif r["fair_total"] == b["total"]:
                    rec["excluded_no_total_lean"] += 1
                elif (r["fair_total"] > b["total"]) == (tot > b["total"]):
                    rec["ou_w"] += 1; w["ou_w"] += 1
                else:
                    rec["ou_l"] += 1; w["ou_l"] += 1

        def fmt(prefix):
            base = f"{w[prefix + '_w']}-{w[prefix + '_l']}"
            extra = w.get(prefix + "_t", 0) or w.get(prefix + "_p", 0)
            return f"{base}-{extra}" if extra else base
        rec["by_week"].append({
            "week": int(week), "su": fmt("su"),
            "ats": fmt("ats") if (w["ats_w"] + w["ats_l"] + w["ats_p"]) else "—",
            "ou": fmt("ou") if (w["ou_w"] + w["ou_l"] + w["ou_p"]) else "—",
        })
    rec["edges_w"] = sum(e["result"] == "W" for e in rec["edges"])
    rec["edges_l"] = sum(e["result"] == "L" for e in rec["edges"])
    rec["edges_p"] = sum(e["result"] == "P" for e in rec["edges"])
    # Preview-delivered record (Dec 15, 2026 audit): flags as actually
    # delivered in previews graded 61-50-1 through Week 14, vs the
    # 62-54-1 retroactive re-grade above (pre-freeze rows recomputed
    # with injuries off). From the freeze onward both records move
    # together, so preview-delivered = re-grade + the audited offset.
    # Always render both, labeled; never quote either bare.
    rec["edges_preview_delivered"] = {
        "w": rec["edges_w"] - 1, "l": rec["edges_l"] - 4,
        "p": rec["edges_p"],
        "basis": ("preview-delivered flags (61-50-1 through Week 14, "
                  "Dec 15 audit); edges_w/l/p is the retroactive "
                  "re-grade (62-54-1 through Week 14)"),
    }
    return rec


def compute_quality(weeks):
    """Live season-to-date quality from graded rows (replaces the frozen
    Oct 17 hardcoded Brier)."""
    brier = smae = tmae = 0.0
    n = 0
    for rows in weeks.values():
        for r in rows:
            if not (r["done"] and r.get("winner") and r.get("as") is not None):
                continue
            y = 1.0 if r["winner"] == "home" else 0.0 if r["winner"] == "away" else 0.5
            brier += (r["p_home"] - y) ** 2
            smae += abs(r["fair_spread"] - (r["hs"] - r["as"]))
            tmae += abs(r["fair_total"] - (r["hs"] + r["as"]))
            n += 1
    if not n:
        return None
    return {"games": n, "brier": round(brier / n, 4),
            "spread_mae": round(smae / n, 2), "total_mae": round(tmae / n, 2),
            "basis": "season-to-date walk-forward rows in week files"}


def compute_aggregates(weeks, clv):
    """Public-safe aggregates: flagged-edge record by edge size and week,
    model-vs-close disagreement (honestly NOT price CLV), calibration."""
    buckets = {"2.0-2.9": [0, 0, 0], "3.0-4.9": [0, 0, 0], "5.0+": [0, 0, 0]}
    by_week = {}
    calib = {"50-60%": [0, 0.0, 0.0], "60-70%": [0, 0.0, 0.0],
             "70-80%": [0, 0.0, 0.0], "80%+": [0, 0.0, 0.0]}
    for week in sorted(weeks.keys(), key=int):
        for r in weeks[week]:
            if not (r["done"] and r.get("winner")):
                continue
            # calibration on the model's favorite
            p_fav = max(r["p_home"], 1 - r["p_home"])
            fav_won = 0.5 if r["winner"] == "tie" else float(
                (r["winner"] == "home") == (r["p_home"] > 0.5))
            key = ("50-60%" if p_fav < 0.6 else "60-70%" if p_fav < 0.7
                   else "70-80%" if p_fav < 0.8 else "80%+")
            c = calib[key]; c[0] += 1; c[1] += p_fav; c[2] += fav_won
            b = r.get("book")
            if not b or not (b.get("flag_spread") or b.get("strong_spread")):
                continue
            if r.get("as") is None or b.get("spread") is None:
                continue
            edge_s = r["fair_spread"] + b["spread"]
            act_s = (r["hs"] - r["as"]) + b["spread"]
            res = "P" if act_s == 0 else "W" if (edge_s > 0) == (act_s > 0) else "L"
            bk = ("2.0-2.9" if abs(edge_s) < 3 else
                  "3.0-4.9" if abs(edge_s) < 5 else "5.0+")
            buckets[bk]["WLP".index(res)] += 1
            bw = by_week.setdefault(int(week), [0, 0, 0])
            bw["WLP".index(res)] += 1
    # model-vs-close disagreement from the CLV log (fair vs last archived
    # line). This is disagreement in points, not closing-line value in
    # price terms; labeled as such everywhere it renders.
    flagged_keys = set()
    for week, rows in weeks.items():
        for r in rows:
            b = r.get("book") or {}
            if b.get("flag_spread") or b.get("strong_spread"):
                flagged_keys.add((r["away"], r["home"], int(week)))
    dis_all, dis_flag = [], []
    for c in clv:
        d = abs(c["fair_spread"] + c["close_spread"])
        dis_all.append(d)
        if (c["away"], c["home"], c["week"]) in flagged_keys:
            dis_flag.append(d)
    return {
        "edges_by_size": {k: {"w": v[0], "l": v[1], "p": v[2]}
                          for k, v in buckets.items()},
        "edges_by_week": {str(k): {"w": v[0], "l": v[1], "p": v[2]}
                          for k, v in sorted(by_week.items())},
        "model_vs_close_pts": {
            "flagged_avg": round(sum(dis_flag) / len(dis_flag), 2) if dis_flag else None,
            "flagged_n": len(dis_flag),
            "all_avg": round(sum(dis_all) / len(dis_all), 2) if dis_all else None,
            "all_n": len(dis_all),
            "note": "avg |model fair - archived close| in points; "
                    "disagreement, not price CLV",
        },
        "calibration": {k: {"n": v[0],
                            "avg_model_pct": round(100 * v[1] / v[0], 1) if v[0] else None,
                            "actual_pct": round(100 * v[2] / v[0], 1) if v[0] else None}
                        for k, v in calib.items()},
    }


def main():
    exported_at = _now()
    # Scores/results change after every game: never trust cached scoreboards
    # for the current season (PFR player caches are fine to reuse intraday).
    import glob
    for f in glob.glob(os.path.join(BASE, "data", "cache", "espn_sb_2026_*.json")):
        os.remove(f)
    data = SeasonData()
    _done = [w for w in range(1, 19)
             if [g for g in data.cur if g["week"] == w]
             and all(g["done"] for g in data.cur if g["week"] == w)]
    MAXDW = max(_done) if _done else 0  # last fully completed week

    # ---- previously exported rows: the freeze source ----
    datadir = os.path.join(BASE, "docs", "data")
    prev = {}
    for week in range(1, 19):
        p = os.path.join(datadir, f"week{week}.json")
        if os.path.exists(p):
            try:
                rows, _meta = load_week_file(p)
                for r in rows:
                    prev[(week, r["away"], r["home"])] = r
            except Exception as e:
                print(f"  [warn] could not load previous week{week}.json: {e}")

    # ---- team params for the JS sim lab (as of latest completed week) ----
    from model import _run_elo
    from ratings import regress_offseason, win_prob, ELO_INIT, ELO_K, _mov_mult
    cur_done = data.done_through(MAXDW)
    off, deff, lg = adjusted_scoring(cur_done)
    off25, deff25, _ = adjusted_scoring(data.prior)
    off25 = {t: v * 0.6 for t, v in off25.items()}
    deff25 = {t: v * 0.6 for t, v in deff25.items()}
    gp = {}
    for g in cur_done:
        gp[g["away"]] = gp.get(g["away"], 0) + 1
        gp[g["home"]] = gp.get(g["home"], 0) + 1

    def shrink(t, v):
        n = gp.get(t, 4)
        return v * n / (n + 8.0)

    teams = set(off) | set(off25)
    off_b = {t: (gp.get(t, 0) / (gp.get(t, 0) + 10.0)) * off.get(t, 0.0) +
                (10.0 / (gp.get(t, 0) + 10.0)) * off25.get(t, 0.0) for t in teams}
    deff_b = {t: (gp.get(t, 0) / (gp.get(t, 0) + 10.0)) * deff.get(t, 0.0) +
                 (10.0 / (gp.get(t, 0) + 10.0)) * deff25.get(t, 0.0) for t in teams}
    off_e, def_e, lg_e, ppg = team_epa(SEASON, MAXDW)
    off_e25, def_e25, _, _ = team_epa(2025)

    def eblend(cur, prior, t):
        n = gp.get(t, 4)
        w = n / (n + 10.0)
        return w * cur.get(t, lg_e) + (1 - w) * (
            lg_e + (prior.get(t, lg_e) - lg_e) * 0.6)

    elo = regress_offseason(_run_elo(data.prior))
    for g in cur_done:
        a, h = g["away"], g["home"]
        ea, eh = elo.get(a, ELO_INIT), elo.get(h, ELO_INIT)
        pa = win_prob(ea, eh, home_team="b")
        sa = 0.5 if g["as"] == g["hs"] else (1.0 if g["as"] > g["hs"] else 0.0)
        k = ELO_K * _mov_mult(abs(g["as"] - g["hs"]), ea - eh)
        sh = k * (sa - pa)
        elo[a], elo[h] = ea + sh, eh - sh

    teams_out = {}
    for t in teams:
        players = []
        try:
            for p in player_tds(t, SEASON):
                players.append({"name": p["name"], "pos": p["pos"],
                                "td": p["td"], "touches": p["touches"]})
        except Exception as e:
            print(f"  [warn] player_tds {t}: {e}")
        teams_out[t] = {
            "srs_off": shrink(t, off_b.get(t, 0.0)),
            "srs_def": shrink(t, deff_b.get(t, 0.0)),
            "epa_off": eblend(off_e, off_e25, t),
            "epa_def": eblend(def_e, def_e25, t),
            "elo": elo.get(t, ELO_INIT),
            "players": players,
        }

    # ---- book archive: lines + flag snapshots, with history ----
    arc_path = os.path.join(datadir, "book_archive.json")
    try:
        archive = json.load(open(arc_path))
    except Exception:
        archive = {}
    for entry in archive.values():
        if entry.get("by"):
            entry["by"] = normalize_provider(entry["by"])

    def archive_line(key, spread, total, fav, by, flag=None, fair=None,
                     pick=None):
        """Record a captured line without erasing history. The first
        flagged snapshot for a game is preserved as preview_flag."""
        by = normalize_provider(by)
        old = archive.get(key)
        entry = {"spread": spread, "total": total, "fav": fav, "by": by,
                 "captured_at": exported_at}
        if old:
            hist = old.get("history", [])
            if (old.get("spread"), old.get("total")) != (spread, total):
                hist.append({k: old.get(k) for k in
                             ("spread", "total", "fav", "by", "captured_at")})
            entry["history"] = hist
            if old.get("preview_flag"):
                entry["preview_flag"] = old["preview_flag"]
        if flag and "preview_flag" not in entry:
            entry["preview_flag"] = {
                "pick": pick, "line": pick_line(spread, pick == key.split("@")[1].split("_")[0]) if pick else None,
                "fair_spread": fair, "captured_at": exported_at}
        archive[key] = entry

    # ---- walk-forward slate for every week ----
    weeks = {}
    teams_by_week = {}
    for g in data.cur:
        teams_by_week.setdefault(g["week"], set()).update([g["away"], g["home"]])
    all_teams = {t for s in teams_by_week.values() for t in s}
    bye_teams = {w: all_teams - teams_by_week.get(w, set()) for w in range(1, 19)}
    lines_week = 0
    for week in range(1, 19):
        games = [g for g in data.cur if g["week"] == week]
        if not games:
            continue
        books = book_lines(week)  # free DraftKings lines via ESPN (upcoming only)
        out = []
        for i, g in enumerate(games):
            key = f"{g['away']}@{g['home']}_{week}"
            prev_row = prev.get((week, g["away"], g["home"]))
            # FREEZE: final games keep the row as delivered (fair, book,
            # flag); only the final score is filled in. A game that was
            # upcoming with a book line at last export and is now final
            # freezes its preview row the same way.
            if g["done"] and prev_row and (prev_row.get("done")
                                           or prev_row.get("book")):
                row = copy.deepcopy(prev_row)
                row["done"] = True
                row["date"] = g["date"]
                row["final"] = f"{g['as']}-{g['hs']}"
                row["as"], row["hs"] = g["as"], g["hs"]
                row["winner"] = ("away" if g["as"] > g["hs"]
                                 else "home" if g["hs"] > g["as"] else "tie")
                row["anytime"] = []
                row["first_td"] = []
                if row.get("book") and row["book"].get("by"):
                    row["book"]["by"] = normalize_provider(row["book"]["by"])
                row["frozen"] = True
                out.append(row)
                continue
            ab = archive.get(key)
            r = predict(g["away"], g["home"], data, max_week=week - 1,
                        sims=10000, seed=week * 100 + i,
                        include_td=not g["done"], use_injuries=not g["done"],
                        game_time=None if g["done"] else g["date"])
            row = {
                "away": r["away"], "home": r["home"], "date": g["date"],
                "done": g["done"],
                "p_home": round(r["p_home"], 3), "p_away": round(r["p_away"], 3),
                "proj_away": round(r["proj_away"], 1),
                "proj_home": round(r["proj_home"], 1),
                "fair_spread": round(r["fair_spread"], 1),
                "fair_total": round(r["fair_total"], 1),
                "divisional": r["divisional"],
                "split": r["split"],
                "wind_mph": r["wind_mph"], "wind_adj": r["wind_adj"],
                "inj_adj": r["inj_adj"],
                "injuries": r["injuries"],
            }
            if not g["done"]:
                tm = turnover_margins(2026, week - 1)
                notes = []
                for t in (g["away"], g["home"]):
                    f = luck_flag(tm.get(t, 0.0))
                    if f:
                        notes.append(f"{t}: {f}")
                if notes:
                    row["notes"] = notes
                row["anytime"] = r.get("anytime", [])
                row["first_td"] = r.get("first_td", [])
                row["td_status"] = r.get("td_status", "unknown")
                b = books.get((g["away"], g["home"]))
                if b and b["spread_home"] is not None:
                    lines_week = max(lines_week, week)
                    edge_s = round(r["fair_spread"] + b["spread_home"], 1)
                    bye_note = None
                    off_bye_h = g["home"] in bye_teams.get(week - 1, set())
                    off_bye_a = g["away"] in bye_teams.get(week - 1, set())
                    if off_bye_h and not off_bye_a:
                        edge_s = round(edge_s - 0.7, 1)
                        bye_note = "home off bye (-0.7 mkt premium)"
                    elif off_bye_a and not off_bye_h:
                        edge_s = round(edge_s + 0.7, 1)
                        bye_note = "away off bye (+0.7 mkt premium)"
                    edge_t = (round(r["fair_total"] - b["total"], 1)
                              if b["total"] is not None else None)
                    keys = key_numbers_crossed(r["fair_spread"], b["spread_home"])
                    flag = abs(edge_s) >= 2.0
                    pick = g["home"] if edge_s > 0 else g["away"]
                    row["book"] = {
                        "spread": b["spread_home"], "total": b["total"],
                        "fav": b["favorite"],
                        "by": normalize_provider(b["provider"]),
                        "captured_at": exported_at,
                        "edge_spread": edge_s, "edge_total": edge_t,
                        "flag_spread": flag,
                        "flag_total": False,  # totals flags OFF (see header)
                        "key_cross": keys,
                        "strong_spread": abs(edge_s) >= 3.0 and bool(keys),
                        "bye_note": bye_note,
                    }
                    archive_line(key, b["spread_home"], b["total"],
                                 b["favorite"], b["provider"],
                                 flag=flag, fair=row["fair_spread"],
                                 pick=pick if flag else None)
                elif ab:
                    edge_s = round(r["fair_spread"] + ab["spread"], 1)
                    edge_t = (round(r["fair_total"] - ab["total"], 1)
                              if ab.get("total") is not None else None)
                    row["book"] = {k: ab.get(k) for k in
                                   ("spread", "total", "fav", "by")}
                    row["book"].update({
                        "edge_spread": edge_s, "edge_total": edge_t,
                        "flag_spread": abs(edge_s) >= 2.0,
                        "flag_total": False,
                        "key_cross": key_numbers_crossed(r["fair_spread"], ab["spread"]),
                        "strong_spread": False,
                    })
            else:
                row["anytime"] = []
                row["first_td"] = []
                if ab:
                    edge_s = round(r["fair_spread"] + ab["spread"], 1)
                    edge_t = (round(r["fair_total"] - ab["total"], 1)
                              if ab.get("total") is not None else None)
                    row["book"] = {k: ab.get(k) for k in
                                   ("spread", "total", "fav", "by")}
                    row["book"].update({
                        "edge_spread": edge_s, "edge_total": edge_t,
                        "flag_spread": abs(edge_s) >= 2.0,
                        "flag_total": False,
                        "key_cross": key_numbers_crossed(r["fair_spread"], ab["spread"]),
                        "strong_spread": False,
                    })
            if g["done"]:
                row["final"] = f"{g['as']}-{g['hs']}"
                row["as"], row["hs"] = g["as"], g["hs"]
                row["winner"] = ("away" if g["as"] > g["hs"]
                                 else "home" if g["hs"] > g["as"] else "tie")
            out.append(row)
        weeks[str(week)] = out
        print(f"week {week}: {len(out)} games", flush=True)

    # ---- write docs/ data files ----
    docs = os.path.join(BASE, "docs")
    os.makedirs(datadir, exist_ok=True)
    for week, games in weeks.items():
        with open(os.path.join(datadir, f"week{week}.json"), "w") as f:
            json.dump({"week": int(week), "exported_at": exported_at,
                       "flags_as_of": exported_at, "games": games}, f)
    with open(os.path.join(datadir, "teams.json"), "w") as f:
        json.dump(teams_out, f)
    quality = compute_quality(weeks)
    # play-by-play freshness (EPA input): report, never hide staleness
    pbp_week = None
    try:
        import csv
        with open(os.path.join(BASE, "data", "pbp_2026.csv")) as fh:
            pbp_week = max(int(r["week"]) for r in csv.DictReader(fh))
    except Exception:
        pass
    td_ok = any(g.get("anytime") for rows in weeks.values() for g in rows
                if not g["done"])
    with open(os.path.join(datadir, "meta.json"), "w") as f:
        json.dump({"lg_pts": lg, "lg_epa": lg_e, "ppg": ppg, "hfa_pts": 1.0,
                   "as_of_week": MAXDW,
                   "completed_through_week": MAXDW,
                   "lines_week": lines_week or None,
                   "exported_at": exported_at,
                   "flags_as_of": exported_at,
                   "quality": quality,
                   "pbp_through_week": pbp_week,
                   "td_status": "ok" if td_ok else
                   "unavailable: player TD source stale/blocked",
                   "backtest_historical": {
                       "brier": 0.2176, "accuracy": 0.603, "games": 63,
                       "note": "Oct 17, 2026 walk-forward, weeks 2-5; "
                               "historical, not current"}}, f)
    with open(os.path.join(datadir, "weeks.json"), "w") as f:
        json.dump(sorted(int(w) for w in weeks), f)
    with open(arc_path, "w") as f:
        json.dump(archive, f)

    # ---- CLV log: fair vs last archived book at final (disagreement) ----
    clv_path = os.path.join(datadir, "clv.json")
    try:
        clv = json.load(open(clv_path))
    except Exception:
        clv = []
    seen = {(c["away"], c["home"], c["week"]) for c in clv}
    for week, games in weeks.items():
        for r in games:
            key = (r["away"], r["home"], int(week))
            if r["done"] and key not in seen:
                ab = archive.get(f"{r['away']}@{r['home']}_{week}")
                if ab:
                    clv.append({
                        "away": r["away"], "home": r["home"], "week": int(week),
                        "fair_spread": r["fair_spread"], "fair_total": r["fair_total"],
                        "close_spread": ab["spread"], "close_total": ab["total"],
                        "final": r.get("final"),
                    })
                    seen.add(key)
    with open(clv_path, "w") as f:
        json.dump(clv, f)

    # Keep manifest.json timestamps in sync with the data export
    # (hand-written audit notes are preserved; only the export
    # stamps move, so the manifest never claims an older export).
    man_path = os.path.join(datadir, "manifest.json")
    try:
        manifest = json.load(open(man_path))
    except Exception:
        manifest = {"notes": []}
    manifest["exported_at"] = exported_at
    manifest["completed_through_week"] = MAXDW
    manifest["lines_week"] = lines_week or None
    with open(man_path, "w") as f:
        json.dump(manifest, f, indent=1)

    rec = grade_record(weeks)
    rec["aggregates"] = compute_aggregates(weeks, clv)
    rec["quality"] = quality
    rec["exported_at"] = exported_at
    with open(os.path.join(datadir, "record.json"), "w") as f:
        json.dump(rec, f)

    import shutil
    shutil.copy(os.path.join(BASE, "site_template.html"),
                os.path.join(docs, "index.html"))
    kb = os.path.getsize(os.path.join(docs, "index.html")) // 1024
    nfiles = len(os.listdir(datadir))
    print(f"docs/index.html ({kb} KB) + {nfiles} data files written")


if __name__ == "__main__":
    main()
