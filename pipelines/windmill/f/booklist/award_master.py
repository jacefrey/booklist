"""Award mastering rules: the awards registry plus Master v2 award rows -> award, category,
cycle and stage records.

Pure functions: no database access. pipelines/award_master.py reads the rows and writes
the result.

Keys (all in the core scope):
  awards            award:<award>
  award_categories  award_category:<award>:<category>
  award_cycles      award_cycle:<award>:<category>:<cycle>
  award_stages      award_stage:<award>:<category>:<cycle>:<work_id>:<stage>

A stage record is one stage one work reached in one cycle, with the evidence of each
source under sources.<source>. This builder owns sources.master_v2; any other source's
evidence on the same record is kept.
"""
import re

LADDER = {"longlist": 1, "shortlist": 2, "winner": 3, "honor": None}
# Master v2's own normalised tier, used when neither the label nor the category says.
TIER_STAGE = {"longlist": "longlist", "finalist/shortlist": "shortlist", "winner": "winner",
              "honor": "honor"}


def norm_list_name(name):
    return re.sub(r"\s+", " ", (name or "").strip()).lower()


def cycle_label(year):
    if year is None:
        return None
    return str(int(year)) if isinstance(year, (int, float)) or str(year).isdigit() else str(year).strip()


def stage_of(label, stages):
    low = (label or "").lower()
    for s in stages:
        if re.search(s["match"], low):
            return s["stage"]
    return None


def category_of(award, label):
    """The category a row's label routes it to: the first category whose match fits, else the default."""
    low = (label or "").lower()
    default = None
    for key, c in award["categories"].items():
        if c.get("match") and re.search(c["match"], low):
            return key
        if c.get("default"):
            default = key
    return default


LABEL = {"longlist": "Longlisted", "shortlist": "Shortlisted", "winner": "Winner", "honor": "Honor"}


def forms_of(reg, cat):
    """The work forms a category admits."""
    return list(cat.get("forms") or reg.get("default_forms") or [])


def registry_category(reg, cid):
    """The registry entry of a category or cycle id (award_category:a:c, award_cycle:a:c:cycle)."""
    _, akey, ckey = cid.split(":")[:3]
    return reg["awards"][akey]["categories"][ckey]


def joint_of(reg, cycle_id):
    return (registry_category(reg, cycle_id).get("joint") or {}).get(cycle_id.split(":", 3)[3])


def cycle_num(c):
    try:
        return int(str(c)[:4])
    except ValueError:
        return None


def held(cat, cycle):
    """The ladder stages a category held in a cycle, by its registry stage periods (winner always)."""
    n = cycle_num(cycle)
    out = []
    for st, p in sorted((cat.get("stages") or {}).items(), key=lambda x: LADDER_ORDER.index(x[0])):
        frm, skip = period(p)
        if n is None or (n >= int(frm) and str(cycle) not in skip):
            out.append(st)
    return out + ["winner"]


def period(p):
    """A stage period: "2001" (held from that cycle), or {from: "1951", except: ["1954"]}."""
    if isinstance(p, dict):
        return p["from"], {str(c) for c in p.get("except", [])}
    return p, set()


LADDER_ORDER = ["longlist", "shortlist", "winner"]


def stage_periods(reg, stages, problems):
    """For categories with stage periods: records of a stage in a cycle before it was held, and held
    stages with no records in a cycle we have (a gap in the history)."""
    by_cycle = {}
    for s in stages.values():
        by_cycle.setdefault(s["cycle_id"], set()).add(s["stage"])
    for cid, have in sorted(by_cycle.items()):
        cat = registry_category(reg, cid)
        if not cat.get("stages") or cat.get("one_off"):
            continue
        cyc = cid.split(":", 3)[3]
        h = held(cat, cyc)
        for st in sorted(have & set(LADDER_ORDER) - set(h)):
            problems.append(f"{cid.split(':', 1)[1]}: {st} records, but the registry has no {st} in that "
                            f"cycle ({cat['stages'][st]})" if st in cat["stages"] else
                            f"{cid.split(':', 1)[1]}: {st} records, but the registry lists no {st} stage")
        for st in [x for x in h if x not in have]:
            problems.append(f"{cid.split(':', 1)[1]}: no {st} records (the {st} was held from "
                            f"{period(cat['stages'][st])[0] if st in cat['stages'] else 'the start'})")


def apply_decisions(stages, decisions, problems):
    """Accepted award_stage decisions (ops.decisions), in key order. data: award, category,
    cycle, work_id, stage, and for an add the label and the claim it rests on.
      award_stage_remove  the stage record goes, whatever its evidence
      award_stage_add     the stage record exists, with the decision as its evidence
    A decision for a record that is already as decided changes nothing but is kept."""
    for d in sorted(decisions, key=lambda d: d["k"]):
        x = d["data"]
        k = f"award_stage:{x['award']}:{x['category']}:{x['cycle']}:{x['work_id']}:{x['stage']}"
        ev = {"decision": d["k"], "reason": d.get("reason"), "claim": x.get("claim")}
        if d["kind"] == "award_stage_remove":
            stages.pop(k, None)
        elif d["kind"] == "award_stage_add":
            doc = stages.setdefault(k, {
                "type": "award_stage", "award_id": f"award:{x['award']}",
                "category_id": f"award_category:{x['award']}:{x['category']}",
                "cycle_id": f"award_cycle:{x['award']}:{x['category']}:{x['cycle']}", "cycle": x["cycle"],
                "work_id": x["work_id"], "stage": x["stage"], "ladder": LADDER[x["stage"]],
                "label": x.get("label") or LABEL[x["stage"]], "votes": None, "sources": {}})
            doc["sources"].setdefault("decision", []).append(ev)
        else:
            problems.append(f"{d['k']}: unknown decision kind {d['kind']}")


def build(reg, lists, rows, decisions=()):
    """reg: the parsed awards.yaml. lists: {list_id: list name}. rows: Master v2 appearances
    ({id, list_id, work_id, year, class_raw, tier, votes, points_raw}).

    Returns {"awards": {key: doc}, "award_categories": ..., "award_cycles": ..., "award_stages": ...,
    "problems": [str]}."""
    by_list = {}
    for akey, a in reg["awards"].items():
        for name in a.get("lists", []):
            by_list[norm_list_name(name)] = akey
    list_award = {lid: by_list.get(norm_list_name(n)) for lid, n in lists.items()}
    problems = [f"registry list not found in Master v2: {n}" for n in
                sorted(set(by_list) - {norm_list_name(n) for n in lists.values()})]

    out = {"awards": {}, "award_categories": {}, "award_cycles": {}, "award_stages": {}, "problems": problems}
    stages = out["award_stages"]

    def add_stage(akey, ckey, cyc, row, stage, label, rule=None):
        k = f"award_stage:{akey}:{ckey}:{cyc}:{row['work_id']}:{stage}"
        doc = stages.get(k)
        if doc is None:
            doc = stages[k] = {
                "type": "award_stage", "award_id": f"award:{akey}",
                "category_id": f"award_category:{akey}:{ckey}", "cycle_id": f"award_cycle:{akey}:{ckey}:{cyc}",
                "cycle": cyc, "work_id": row["work_id"], "stage": stage, "ladder": LADDER[stage],
                "label": label, "votes": row.get("votes"), "sources": {"master_v2": []}}
        ev = {"appearance_id": row["id"], "list_id": row["list_id"], "class": row.get("class_raw"),
              "tier": row.get("tier")}
        if rule:
            ev["rule"] = rule
        if ev not in doc["sources"]["master_v2"]:
            doc["sources"]["master_v2"].append(ev)

    for row in rows:
        akey = list_award.get(row["list_id"])
        if not akey:
            continue
        a = reg["awards"][akey]
        label = (row.get("class_raw") or "").strip()
        ckey = category_of(a, label)
        cat = a["categories"][ckey]
        cyc = cat.get("cycle") or cycle_label(row.get("year"))
        if cyc is None:
            problems.append(f"{row['id']}: no cycle ({akey})")
            continue
        stage = stage_of(label, reg["stages"]) or cat.get("default_stage") or TIER_STAGE.get(row.get("tier"))
        if not stage:
            problems.append(f"{row['id']}: no stage for label {label!r} ({akey}/{ckey} {cyc})")
            continue
        shown = cat.get("label") if cat.get("winner_rule") == "most_votes" else (label or stage.capitalize())
        add_stage(akey, ckey, cyc, row, stage, shown)
        if cat.get("cycle") and row.get("year") is not None:
            # A one-off contest: the row's year is the book's original win, kept as evidence.
            stages[f"award_stage:{akey}:{ckey}:{cyc}:{row['work_id']}:{stage}"]["sources"]["master_v2"][-1][
                "year"] = cycle_label(row["year"])
            orig = cat.get("originals")
            if orig:
                add_stage(akey, orig, cycle_label(row["year"]), row, "winner", "Winner",
                          rule=f"implied: {cat['name']} chose among the {a['categories'][orig]['name']} winners")
        imp = cat.get("implies")
        if imp and stage == "winner":
            add_stage(akey, imp, cyc, row, "winner", "Winner",
                      rule=f"implied: {cat['name']} is chosen from the {a['categories'][imp]['name']} winners")

    # Reader-voted categories: the most-voted nominee of a cycle is its winner.
    for akey, a in reg["awards"].items():
        for ckey, cat in a["categories"].items():
            if cat.get("winner_rule") != "most_votes":
                continue
            cycles = {}
            for s in [s for s in stages.values() if s["category_id"] == f"award_category:{akey}:{ckey}"
                      and s["stage"] != "winner"]:
                cycles.setdefault(s["cycle"], []).append(s)
            for cyc, ss in cycles.items():
                top = max((s["votes"] or 0) for s in ss)
                tops = [s for s in ss if top and s["votes"] == top]
                if len(tops) != 1:
                    problems.append(f"{a['name']} {cat['name']} {cyc}: {len(tops)} nominees share the most votes"
                                    f" ({top}); no winner chosen")
                    continue
                s = tops[0]
                ev = s["sources"]["master_v2"][0]
                add_stage(akey, ckey, cyc, {"id": ev["appearance_id"], "list_id": ev["list_id"],
                                            "work_id": s["work_id"], "votes": s["votes"],
                                            "class_raw": ev["class"], "tier": ev["tier"]},
                          "winner", "Winner (most votes)", rule="most votes in the final round")

    apply_decisions(stages, decisions, problems)

    # Several winners in one cycle: a joint prize, or rows labelled with the wrong cycle
    # (a publication year for an award year) or the wrong stage. Listed to check.
    # The registry's joint cycles are expected (that many winners, no more).
    win = {}
    for s in stages.values():
        if s["stage"] == "winner":
            win.setdefault(s["cycle_id"], []).append(s["work_id"])
    for cid, ws in sorted(win.items()):
        joint = joint_of(reg, cid)
        if len(ws) > 1 and len(ws) != joint:
            problems.append(f"{cid.split(':', 1)[1]}: {len(ws)} winners "
                            + (f"(the registry has {joint} joint winners)" if joint else
                               "(joint, or a wrong cycle or stage)"))
    stage_periods(reg, stages, problems)

    # Cycles, categories and awards from what the stages cover.
    for s in stages.values():
        akey, ckey = s["award_id"].split(":", 1)[1], s["category_id"].rsplit(":", 1)[1]
        cy = out["award_cycles"].setdefault(s["cycle_id"], {
            "type": "award_cycle", "award_id": s["award_id"], "category_id": s["category_id"],
            "cycle": s["cycle"], "announced": {}, "counts": {}})
        cy["counts"][s["stage"]] = cy["counts"].get(s["stage"], 0) + 1
        cat = reg["awards"][akey]["categories"][ckey]
        if cat.get("stages"):
            cy["stages_held"] = held(cat, s["cycle"])
        if joint_of(reg, s["cycle_id"]):
            cy["joint_winners"] = joint_of(reg, s["cycle_id"])
    for akey, a in reg["awards"].items():
        lids = sorted(lid for lid, k in list_award.items() if k == akey)
        for ckey, cat in a["categories"].items():
            cycs = sorted(c["cycle"] for c in out["award_cycles"].values()
                          if c["category_id"] == f"award_category:{akey}:{ckey}")
            out["award_categories"][f"award_category:{akey}:{ckey}"] = {
                "type": "award_category", "award_id": f"award:{akey}", "key": ckey, "name": cat["name"],
                "names": cat.get("names", []), "one_off": bool(cat.get("one_off")),
                "default": bool(cat.get("default")), "implies": (f"award_category:{akey}:{cat['implies']}"
                                                                 if cat.get("implies") else None),
                "winner_rule": cat.get("winner_rule"), "forms": forms_of(reg, cat),
                "stage_periods": cat.get("stages"), "joint": cat.get("joint"),
                "first_cycle": cycs[0] if cycs else None, "last_cycle": cycs[-1] if cycs else None,
                "n_cycles": len(cycs)}
        out["awards"][f"award:{akey}"] = {
            "type": "award", "key": akey, "name": a["name"], "names": a.get("names", []), "kind": a["kind"],
            "ended": a.get("ended"), "wikidata": None, "master_v2_lists": lids,
            "categories": [f"award_category:{akey}:{c}" for c in a["categories"]]}
    return out
