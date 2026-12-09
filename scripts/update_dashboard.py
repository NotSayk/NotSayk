#!/usr/bin/env python3
"""Refresh the profile's live data: the « En chiffres » and « Activité récente » sections of the README.

Run by .github/workflows/dashboard.yml. Needs GITHUB_TOKEN; uses METRICS_TOKEN instead when set
(a personal token lets the contribution counts include private contributions).
Only public repositories and public events are ever shown.
"""
import json
import os
import re
import sys
import urllib.request
from collections import OrderedDict
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

USER = "NotSayk"
ORG = "MiniGamesSayk"
# Repos and languages left out of the language stats: code mostly not written by hand.
LANG_EXCLUDE = {"NotSayk/goldmine"}
LANG_EXCLUDE_OWNERS = {ORG}
LANG_EXCLUDE_LANGS = {"TypeScript", "C++"}
MAX_ACTIVITY = 8

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
TZ = ZoneInfo("Europe/Paris")
MONTHS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]


TOKEN = os.environ.get("METRICS_TOKEN") or os.environ.get("GITHUB_TOKEN", "")


# ---------------------------------------------------------------- GitHub API
def api(path, data=None):
    url = path if path.startswith("https://") else f"https://api.github.com/{path.lstrip('/')}"
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data else None)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("User-Agent", f"{USER}-profile-dashboard")
    if TOKEN:
        req.add_header("Authorization", f"Bearer {TOKEN}")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def try_api(path, default, data=None):
    try:
        return api(path, data)
    except Exception as exc:  # one failing endpoint must not sink the whole refresh
        print(f"warning: {path}: {exc}", file=sys.stderr)
        return default


def public_repos():
    repos = try_api(f"users/{USER}/repos?per_page=100&type=owner", [])
    repos += try_api(f"orgs/{ORG}/repos?per_page=100&type=public", [])
    return [r for r in repos if not r.get("private")]


CONTRIB_QUERY = """
query($login: String!) {
  user(login: $login) {
    contributionsCollection {
      totalCommitContributions
      totalPullRequestContributions
      totalIssueContributions
      contributionCalendar {
        totalContributions
        weeks { contributionDays { date contributionCount } }
      }
    }
  }
}"""


def contributions():
    res = try_api("graphql", None, {"query": CONTRIB_QUERY, "variables": {"login": USER}})
    try:
        return res["data"]["user"]["contributionsCollection"]
    except (TypeError, KeyError):
        return None


# ---------------------------------------------------------------- numbers
def streaks(days):
    """Current and longest run of days with at least one contribution."""
    longest = run = 0
    for d in days:
        run = run + 1 if d["contributionCount"] else 0
        longest = max(longest, run)
    current = 0
    today = date.today().isoformat()
    for i, d in enumerate(reversed(days)):
        if d["contributionCount"]:
            current += 1
        elif i == 0 and d["date"] == today:
            continue  # today isn't over yet
        else:
            break
    return current, longest


def languages(repos):
    totals = {}
    for r in repos:
        if r.get("fork") or r["full_name"] in LANG_EXCLUDE or r["owner"]["login"] in LANG_EXCLUDE_OWNERS:
            continue
        for lang, size in try_api(f"repos/{r['full_name']}/languages", {}).items():
            if lang in LANG_EXCLUDE_LANGS:
                continue
            totals[lang] = totals.get(lang, 0) + size
    total = sum(totals.values()) or 1
    ranked = sorted(totals.items(), key=lambda kv: -kv[1])
    top = [(lang, size / total) for lang, size in ranked[:6]]
    rest = sum(size for _, size in ranked[6:]) / total
    if rest > 0.005:
        top.append(("Autres", rest))
    return top


def fmt(n):
    return f"{n:,}".replace(",", " ")


# ---------------------------------------------------------------- stats
def esc(text):
    """Escape for Markdown link labels."""
    return text.replace("[", "(").replace("]", ")").replace("|", "/")


def pct(share):
    return f"{share * 100:.1f}".replace(".", ",") + " %"


def stats_lines(c, repos, langs):
    days = [d for w in c["contributionCalendar"]["weeks"] for d in w["contributionDays"]]
    _, longest = streaks(days)
    lines = [
        "| Contributions (12 mois) | Commits | Pull requests | Plus longue série | Dépôts publics |",
        "|:--|:--|:--|:--|:--|",
        f"| {fmt(c['contributionCalendar']['totalContributions'])} | {fmt(c['totalCommitContributions'])}"
        f" | {fmt(c['totalPullRequestContributions'])} | {longest} jour{'s' if longest > 1 else ''} | {fmt(len(repos))} |",
    ]
    if langs:
        lines += ["", "Langages : " + " · ".join(f"{lang} {pct(share)}" for lang, share in langs)]
    return lines


# ---------------------------------------------------------------- activity
def link(repo):
    return f"[{repo}](https://github.com/{repo})"


def describe(e):
    """One French line for an event, or None to skip it."""
    p, repo = e.get("payload", {}), e["repo"]["name"]
    t = e["type"]
    if t == "PushEvent":
        return None  # pushes are grouped separately
    if t == "CreateEvent":
        kind = p.get("ref_type")
        if kind == "repository":
            return f"Création du dépôt {link(repo)}"
        if kind == "tag":
            return f"Tag `{p.get('ref')}` sur {link(repo)}"
        return None
    if t == "PullRequestEvent":
        pr = p.get("pull_request", {})
        action = p.get("action")
        if action == "closed":
            action = "merged" if pr.get("merged") else "closed"
        verb = {"opened": "ouverte", "merged": "fusionnée", "closed": "fermée", "reopened": "rouverte"}.get(action)
        if not verb:
            return None
        title = f"#{pr.get('number', '')} {pr.get('title', '')}".strip()
        return f"PR {verb} sur {link(repo)} : [{esc(title)}]({pr.get('html_url', '')})"
    if t == "IssuesEvent":
        verb = {"opened": "ouverte", "closed": "fermée"}.get(p.get("action"))
        if not verb:
            return None
        issue = p.get("issue", {})
        return f"Issue {verb} sur {link(repo)} : [#{issue.get('number', '')} {esc(issue.get('title', ''))}]({issue.get('html_url', '')})"
    if t == "ReleaseEvent" and p.get("action") == "published":
        rel = p.get("release", {})
        return f"Version [{esc(rel.get('tag_name', ''))}]({rel.get('html_url', '')}) publiée sur {link(repo)}"
    if t == "PublicEvent":
        return f"{link(repo)} est maintenant public"
    if t == "ForkEvent":
        return f"Fork de {link(repo)}"
    if t == "WatchEvent":
        return f"Étoile ajoutée à {link(repo)}"
    return None


def activity_lines():
    events = try_api(f"users/{USER}/events/public?per_page=100", [])
    events += try_api(f"orgs/{ORG}/events?per_page=100", [])
    uniq = {e["id"]: e for e in events if e.get("public")}
    ordered = sorted(uniq.values(), key=lambda e: e["created_at"], reverse=True)

    entries = OrderedDict()  # key -> [when, text]; pushes on one repo the same day are merged
    for e in ordered:
        when = datetime.fromisoformat(e["created_at"].replace("Z", "+00:00")).astimezone(TZ)
        repo = e["repo"]["name"]
        if e["type"] == "PushEvent":
            key = ("push", repo, when.date())
            commits = e.get("payload", {}).get("size") or len(e.get("payload", {}).get("commits") or [])
            entry = entries.setdefault(key, [when, 0, 0])
            entry[1] += 1
            entry[2] += commits
        else:
            text = describe(e)
            if text:
                entries[(e["id"],)] = [when, text]
        if len(entries) >= MAX_ACTIVITY:
            break

    lines = []
    for key, entry in entries.items():
        when = entry[0]
        if key[0] == "push":
            pushes, commits = entry[1], entry[2]
            if commits:
                what = f"{commits} commit{'s' if commits > 1 else ''} poussé{'s' if commits > 1 else ''}"
            else:
                what = f"{pushes} push{'s' if pushes > 1 else ''}"
            text = f"{what} sur {link(key[1])}"
        else:
            text = entry[1]
        lines.append(f"- `{when.day:02d} {MONTHS[when.month - 1]}` {text}")
    return lines or ["_Aucune activité publique récente._"]


def replace_section(text, name, lines):
    block = f"<!--START_SECTION:{name}-->\n" + "\n".join(lines) + f"\n<!--END_SECTION:{name}-->"
    pattern = rf"<!--START_SECTION:{name}-->.*?<!--END_SECTION:{name}-->"
    return re.sub(pattern, lambda _: block, text, flags=re.S)


def main():
    text = README.read_text()
    repos = public_repos()
    c = contributions()
    if c and repos:
        text = replace_section(text, "stats", stats_lines(c, repos, languages(repos)))
    else:
        print("warning: stats unavailable, keeping the previous numbers", file=sys.stderr)
    text = replace_section(text, "activity", activity_lines())
    README.write_text(text)


if __name__ == "__main__":
    main()
