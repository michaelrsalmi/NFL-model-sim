"""Touchdown-scorer module.

Method: a team's expected TDs come from the game sim (lambda / ~7 pts per TD).
Each skill player's TD share (season rushing+receiving TDs, small prior so
zero-TD players get a nonzero dart price) sets their per-game TD expectation.

  P(anytime TD) = 1 - exp(-lambda_player)      (Poisson, at least one)
  P(first TD)   = share of all TD expectation x P(any TD is scored)

This mirrors how books price the market: team total -> player shares.
"""
import math

PTS_PER_TD = 7.0
PRIOR_TD = 0.25   # regression prior (TDs) per skill player


def player_expectations(players, team_exp_tds):
    """players: list of {name,pos,team,td,touches,...}.

    Share = 50% TD share + 50% touch share (both with small priors).
    Touch share predicts future TDs better than past TDs alone, which
    stops one hot streak (e.g. a QB's rushing TDs) from breaking the board.
    """
    n = len(players) or 1
    tot_td = sum(p["td"] for p in players)
    tot_touch = sum(p["touches"] for p in players)
    out = []
    for p in players:
        td_share = (p["td"] + 0.5) / (tot_td + 0.5 * n)
        touch_share = (p["touches"] + 5.0) / (tot_touch + 5.0 * n)
        share = 0.5 * td_share + 0.5 * touch_share
        lam = team_exp_tds * share
        out.append({**p, "share": share, "lam": lam,
                    "p_anytime": 1.0 - math.exp(-lam)})
    return out


def fair_odds(p):
    """American odds for probability p (None if p<=0)."""
    if p <= 0:
        return None
    if p >= 1:
        return -10000
    if p > 0.5:
        return int(round(-100 * p / (1 - p)))
    return int(round(100 * (1 - p) / p))


def first_td_probs(all_players):
    """all_players: expectations from both teams (with 'lam')."""
    total_lam = sum(p["lam"] for p in all_players)
    p_any_td = 1.0 - math.exp(-total_lam)
    out = []
    for p in all_players:
        w = p["lam"] / total_lam if total_lam else 0.0
        out.append({**p, "p_first": w * p_any_td})
    return out


def build_td_board(away_players, home_players, lam_a, lam_h, scratches=()):
    """Full anytime + first-TD board for a matchup."""
    exp_a = lam_a / PTS_PER_TD
    exp_h = lam_h / PTS_PER_TD
    ap = [p for p in player_expectations(away_players, exp_a)
          if p["name"] not in scratches]
    hp = [p for p in player_expectations(home_players, exp_h)
          if p["name"] not in scratches]
    board = first_td_probs(ap + hp)
    for p in board:
        p["any_odds"] = fair_odds(p["p_anytime"])
        p["first_odds"] = fair_odds(p["p_first"])
    anytime = sorted(board, key=lambda p: -p["p_anytime"])
    first = sorted(board, key=lambda p: -p["p_first"])
    return anytime, first


# ---- fair pricing vs a book price (Dec 15, 2026 brief) ----
# Anytime-TD markets carry high hold; a model probability alone is not a
# bet. Value requires EV after shrinking the model toward the market.

def implied_prob(american_odds):
    """Break-even probability of an American price."""
    if american_odds is None:
        return None
    if american_odds < 0:
        return -american_odds / (-american_odds + 100.0)
    return 100.0 / (american_odds + 100.0)


def ev_per_unit(p, american_odds):
    """Expected profit per 1 unit staked at the offered price."""
    if p is None or american_odds is None:
        return None
    payout = (american_odds / 100.0 if american_odds > 0
              else 100.0 / -american_odds)
    return p * payout - (1.0 - p)


def shrink_prob(p_model, p_market, w_model=0.6):
    """Logit-space blend of model and market probability.

    Default 60% model / 40% market; estimate per position/odds bucket
    from CLV once a price ledger exists (see GOAL.md roadmap).
    """
    if p_market is None:
        return p_model
    def logit(p):
        p = min(max(p, 1e-6), 1 - 1e-6)
        return math.log(p / (1 - p))
    z = w_model * logit(p_model) + (1 - w_model) * logit(p_market)
    return 1.0 / (1.0 + math.exp(-z))


def odds_tier(american_odds):
    """Long-shot tier label. +201..+800 is the historically supported
    NFL construction band; tier alone is never an edge."""
    if american_odds is None:
        return None
    if american_odds <= 200:
        return "<=+200"
    if american_odds <= 400:
        return "+201-400 core"
    if american_odds <= 800:
        return "+401-800"
    return "+801+ fun-money"


def value_flag(p_model, offered_odds, p_market=None, min_ev=0.05):
    """Flag only when market-shrunk EV clears the threshold.

    Returns dict(label, p_shrunk, ev, tier). First-TD is never flagged
    here: it stays informational until separately validated.
    """
    p = shrink_prob(p_model, p_market)
    ev = ev_per_unit(p, offered_odds)
    label = "pass"
    if ev is not None and ev >= 0.10:
        label = "strong value"
    elif ev is not None and ev >= min_ev:
        label = "value"
    elif ev is not None and ev >= 0:
        label = "watch"
    return {"label": label, "p_shrunk": p, "ev": ev,
            "tier": odds_tier(offered_odds),
            "fair_odds": fair_odds(p_model)}
