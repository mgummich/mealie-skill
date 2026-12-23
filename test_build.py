#!/usr/bin/env python3
"""Tests for build.py — plain asserts, run with: python3 test_build.py."""
import http.server
import json
import os
import re
import sys
import tempfile
import threading
import types

import build


def load_ctx():
    """Import mealie_ctx from skill/scripts.

    Returns:
        The imported module; its HTTP calls are never exercised here.
    """
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "skill", "scripts"))
    import mealie_ctx
    return mealie_ctx

# 1. Tool lines disappear in the standalone rendering, the rest stays line for line.
src = "Head\n\n    audit foods          # or: audit units\n\nText\n"
assert build.render_standalone(src) == "Head\n\n\nText\n"
assert build.render_agent(src) == src

# 2. Region markers: the agent keeps the content without markers, standalone
#    replaces it.
src = ("Before\n<!-- agent-only -->\nLine A\nLine B\n"
       "<!-- standalone: Replacement. -->\nAfter\n")
assert build.render_agent(src) == "Before\nLine A\nLine B\nAfter\n"
assert build.render_standalone(src) == "Before\nReplacement.\nAfter\n"

# 3. Unpaired markers abort.
for bad in ("<!-- agent-only -->\nx\n", "x\n<!-- standalone: y -->\n"):
    try:
        build.render_standalone(bad)
        raise AssertionError("no abort for: " + bad)
    except SystemExit:
        pass

# 4. rewrite: single pass, no cascading, longest key first.
m = build.MAPPINGS["cursor"]
line = "python .agents/skills/mealie/scripts/mealie_ctx.py apply"
assert build.rewrite(line, m) == "python mealie/scripts/mealie_ctx.py apply"
assert build.rewrite("scripts/mealie_ctx.py", m) == "mealie/scripts/mealie_ctx.py"
assert build.rewrite("references/foods.md", m) == ".cursor/rules/mealie-foods.mdc"
assert (build.rewrite("references/foods.md", build.MAPPINGS["agents-md"])
        == "mealie/references/foods.md")

# 5. AGENTS.md merge: idempotent, foreign content survives.
block = "Router v1\n"
fresh = build.merge_agents_md(None, block)
assert fresh == "<!-- mealie:begin -->\nRouter v1\n<!-- mealie:end -->\n"
assert build.merge_agents_md(fresh, block) == fresh          # idempotent
with_context = "# Project\n\n" + fresh + "\nFooter\n"
v2 = build.merge_agents_md(with_context, "Router v2\n")
assert "Router v2" in v2 and "Router v1" not in v2
assert v2.startswith("# Project\n") and v2.rstrip().endswith("Footer")
without_markers = "# Project\n"
appended = build.merge_agents_md(without_markers, block)
assert appended.startswith("# Project\n")
assert appended.rstrip().endswith("<!-- mealie:end -->")

# 6. AGENTS.md merge edge cases: empty, begin without end, marker in prose.
assert build.merge_agents_md("", block) == fresh
assert build.merge_agents_md("  \n", block) == fresh
try:
    build.merge_agents_md("<!-- mealie:begin -->\nbroken\n", block)
    raise AssertionError("no abort for begin without end")
except SystemExit:
    pass
prose = ("Everything between <!-- mealie:begin --> and the end belongs to the "
         "skill.\n\n" + fresh + "\nFooter\n")
v3 = build.merge_agents_md(prose, "Router v3\n")
assert v3.startswith("Everything between")        # prose untouched
assert "Router v3" in v3 and "Router v1" not in v3
assert v3.rstrip().endswith("Footer")

# 7. Standalone markers can keep a tool line (--check-urls and the like).
src = ("<!-- agent-only -->\n    audit links\n    audit links --check-urls\n"
       "<!-- standalone:     audit links --check-urls -->\n")
assert build.render_standalone(src) == "    audit links --check-urls\n"

# 8. Content language: the placeholder is substituted in both renderings and
#    inside a standalone replacement, and the default applies without --lang.
src = ("All content in ${CONTENT_LANG}.\n<!-- agent-only -->\nx\n"
       "<!-- standalone: Prose in ${CONTENT_LANG}. -->\n")
assert build.render_agent(src, "Deutsch") == "All content in Deutsch.\nx\n"
assert (build.render_standalone(src, "Deutsch")
        == "All content in Deutsch.\nProse in Deutsch.\n")
assert build.set_language("in ${CONTENT_LANG}") == "in " + build.DEFAULT_LANG
assert build.DEFAULT_LANG
assert build.LANG_TOKEN not in build.render_agent(src)

# 9. No placeholder survives into a rendered target.
for name in ("SKILL.md", "workflow.md"):
    assert build.LANG_TOKEN not in build.render_agent(build._read(name), "X")
for ref, _ in build.MODES:
    text = build._read("references", ref)
    assert build.LANG_TOKEN not in build.render_agent(text, "X")
    assert build.LANG_TOKEN not in build.render_standalone(text, "X")

# 10. Credentials: env file parsing, .env fallback and precedence.
mealie_ctx = load_ctx()

parsed = mealie_ctx.parse_env(
    "# comment\n\nexport MEALIE_URL=https://m.example.org/ \n"
    'MEALIE_TOKEN="tok=en"\nOTHER=ignored\nbroken line\n')
assert parsed == {"MEALIE_URL": "https://m.example.org/",
                  "MEALIE_TOKEN": "tok=en"}, parsed

with tempfile.TemporaryDirectory() as tmp:
    own = os.path.join(tmp, ".mealie.env")
    dotenv = os.path.join(tmp, ".env")
    with open(own, "w", encoding="utf-8") as fh:
        fh.write("MEALIE_TOKEN=own-token\n")
    with open(dotenv, "w", encoding="utf-8") as fh:
        fh.write("MEALIE_URL=https://from-dotenv\nMEALIE_TOKEN=dotenv-token\n")
    mealie_ctx.ENV_FILE, mealie_ctx.ENV_FALLBACK = own, dotenv
    for key in ("MEALIE_URL", "MEALIE_TOKEN"):
        os.environ.pop(key, None)

    cfg = mealie_ctx.read_cfg()                       # .mealie.env wins over .env
    assert cfg == {"MEALIE_URL": "https://from-dotenv",
                   "MEALIE_TOKEN": "own-token"}, cfg

    os.environ["MEALIE_TOKEN"] = "env-token"          # the environment wins
    assert mealie_ctx.read_cfg()["MEALIE_TOKEN"] == "env-token"

    mealie_ctx.ENV_FILE = os.path.join(tmp, "gone")   # a .env alone is enough
    del os.environ["MEALIE_TOKEN"]
    assert mealie_ctx.read_cfg()["MEALIE_TOKEN"] == "dotenv-token"

    mealie_ctx.ENV_FALLBACK = os.path.join(tmp, "gone-too")
    try:
        mealie_ctx.conn()
        raise AssertionError("conn() did not abort without credentials")
    except SystemExit as e:
        assert "setup" in str(e), e

# 11. slim(): the noise goes, everything a write needs survives.
recipe: dict = {
    "id": "r1", "userId": "u1", "groupId": "g1", "householdId": "h1",
    "name": "Lentil curry", "slug": "lentil-curry",
    "description": "Quick weeknight curry.",
    "dateAdded": "2024-01-01", "dateUpdated": "2024-02-02",
    "createdAt": "2024-01-01T10:00:00", "updatedAt": "2024-02-02T10:00:00",
    "lastMade": None, "rating": None, "orgURL": "https://example.org/curry",
    "image": "abc", "totalTime": "PT30M", "prepTime": None,
    "recipeServings": 4, "recipeYield": "4 servings",
    "recipeCategory": [{"id": "c1", "name": "Main course", "slug": "main-course",
                        "groupId": "g1"}],
    "tags": [{"id": "t1", "name": "quick", "slug": "quick", "groupId": "g1"}],
    "tools": [],
    "recipeIngredient": [{
        "quantity": 200, "note": "rinsed", "isFood": True,
        "disableAmount": False, "display": "200 g red lentils, rinsed",
        "title": None, "originalText": "200 g red lentils",
        "referenceId": "ref-1",
        "unit": {"id": "u-g", "name": "gram", "pluralName": "grams",
                 "abbreviation": "g", "useAbbreviation": True,
                 "fraction": True, "aliases": [], "createdAt": "2023-01-01",
                 "updatedAt": "2023-01-01"},
        "food": {"id": "f-1", "name": "red lentils", "pluralName": None,
                 "description": "", "labelId": "l1",
                 "label": {"id": "l1", "name": "Pantry"}, "aliases": [],
                 "householdsWithIngredientFood": [], "onHand": False,
                 "createdAt": "2023-01-01", "updatedAt": "2023-01-01"},
    }],
    "recipeInstructions": [{"id": "s1", "title": "", "summary": "",
                            "text": "Simmer the lentils.",
                            "ingredientReferences": [{"referenceId": "ref-1"}]}],
    "notes": [{"title": "Tip", "text": "Better the next day."}],
    "nutrition": {"calories": "420", "fatContent": None},
    "settings": {"public": True, "showNutrition": False},
    "assets": [], "comments": [], "extras": {}, "isOcrRecipe": False,
}
lean = mealie_ctx.slim(recipe, keep_slug=True)

for gone in ("userId", "groupId", "householdId", "dateAdded", "dateUpdated",
             "createdAt", "updatedAt", "settings", "comments", "extras",
             "isOcrRecipe", "lastMade", "rating", "prepTime", "assets",
             "tools"):
    assert gone not in lean, gone
for kept in ("id", "name", "slug", "description", "orgURL", "image",
             "totalTime", "recipeServings", "recipeYield", "recipeCategory",
             "tags", "recipeIngredient", "recipeInstructions", "notes",
             "nutrition"):
    assert kept in lean, kept

ing = lean["recipeIngredient"][0]
assert ing["referenceId"] == "ref-1"            # instructions link to it
assert ing["originalText"] == "200 g red lentils"
assert "display" not in ing                     # rendered duplicate
assert ing["food"] == {"id": "f-1", "name": "red lentils"}, ing["food"]
assert ing["unit"] == {"id": "u-g", "name": "gram", "pluralName": "grams",
                       "abbreviation": "g"}, ing["unit"]
step = lean["recipeInstructions"][0]
assert step["text"] == "Simmer the lentils." and step["id"] == "s1"
assert "summary" not in step
assert step["ingredientReferences"] == [{"referenceId": "ref-1"}]
assert lean["nutrition"] == {"calories": "420"}   # null entries dropped
assert lean["recipeCategory"] == [{"id": "c1", "name": "Main course"}]

# the point of the exercise
before = len(json.dumps(recipe, ensure_ascii=False, indent=1))
after = len(json.dumps(lean, ensure_ascii=False, indent=1))
assert after < before * 0.55, (before, after)
assert mealie_ctx.slim(recipe)                   # without keep_slug: no slug
assert "slug" not in mealie_ctx.slim(recipe)

# 12. apply: per-action slugs, and a rename carries the new slug forward.
calls: list = []
# set_image verifies the stored file over HTTP; the fake instance has none.
mealie_ctx.image_stored = lambda recipe_id: True


def fake_mreq(method, path, **kw):
    """Record one API call and answer a PATCH with a re-derived slug.

    Args:
        method: HTTP method.
        path: Path below /api.
        **kw: Ignored request payload.

    Returns:
        The recipe as Mealie would return it after the write.
    """
    calls.append((method, path))
    name = (kw.get("json") or {}).get("name")
    slug = path.rsplit("/", 1)[-1]
    return {"slug": "red-lentil-curry" if name else slug}


with tempfile.TemporaryDirectory() as tmp:
    plan = os.path.join(tmp, "actions.json")
    with open(plan, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"actions": [
            {"op": "patch_recipe",
             "payload": {"slug": "lentil-curry", "name": "Red lentil curry"}},
            {"op": "patch_recipe",
             "payload": {"slug": "pumpkin-soup", "description": "Autumn soup."}},
            {"op": "patch_recipe", "payload": {"totalTime": "PT30M"}},
            {"op": "set_image",
             "payload": {"slug": "lentil-curry", "url": "https://e.example/1.jpg"}},
        ]}))
    mealie_ctx.mreq = fake_mreq
    mealie_ctx.INDEX = os.path.join(tmp, "no-index.json")
    mealie_ctx.CHANGELOG = os.path.join(tmp, "changelog.jsonl")
    args = types.SimpleNamespace(file=plan, slug="fallback-recipe", dry_run=False)
    mealie_ctx.cmd_apply(args)
    logged = [json.loads(x) for x in
              open(mealie_ctx.CHANGELOG, encoding="utf-8")]

writes = [p for m, p in calls if m != "GET"]
assert writes[0] == "/recipes/lentil-curry", calls         # slug from the payload
assert writes[1] == "/recipes/pumpkin-soup", calls         # a second recipe
assert writes[2] == "/recipes/fallback-recipe", calls      # falls back to --slug
# the rename is followed: the image lands on the new slug, not on a 404
assert writes[3] == "/recipes/red-lentil-curry/image", calls
assert args.slug == "fallback-recipe"                      # never renamed itself
# every patch reads the recipe first, so the changelog holds what it overwrote
assert calls[0] == ("GET", "/recipes/lentil-curry"), calls
assert [r["op"] for r in logged] == ["patch_recipe"] * 3 + ["set_image"]
assert logged[1]["before"] == {"description": None}, logged[1]
assert logged[1]["target"] == {"slug": "pumpkin-soup"}, logged[1]

# an action file without any slug aborts instead of writing to nothing
with tempfile.TemporaryDirectory() as tmp:
    plan = os.path.join(tmp, "actions.json")
    with open(plan, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(
            {"actions": [{"op": "patch_recipe", "payload": {"name": "X"}}]}))
    try:
        mealie_ctx.cmd_apply(
            types.SimpleNamespace(file=plan, slug=None, dry_run=False))
        raise AssertionError("patch_recipe without a slug did not abort")
    except SystemExit as e:
        assert "slug" in str(e), e

# 12b. writes are sanitized, reads paginate only on collections, and a
#      rename into a name another food holds aborts before the first write.
dirty = {"name": "Flour", "description": "", "createdAt": "2024-01-01",
         "label": {"id": "l1"}, "labelId": "l1",
         "aliases": [{"name": "wheat flour", "updatedAt": "2024-01-01"}]}
clean = mealie_ctx.sanitize(dirty)
assert "createdAt" not in clean and "label" not in clean, clean
assert clean["labelId"] == "l1"                  # the id survives, the object goes
assert clean["description"] == ""                # empty is an answer, not noise
assert clean["aliases"] == [{"name": "wheat flour"}], clean["aliases"]

seen: list = []


def spy_mreq(method, path, **kw):
    """Record method, path and params, and answer with an empty envelope."""
    seen.append((method, path, kw.get("params")))
    return {"items": []}


mealie_ctx.mreq = spy_mreq
mealie_ctx.mget("/foods")
mealie_ctx.mget("/foods/f-1")
assert seen[0][2] == {"perPage": 200}, seen[0]   # a collection paginates
assert seen[1][2] == {}, seen[1]                 # a single object does not

# a page is not the table: an instance with 225 foods answers 200 and says
# so, and every audit worked on the subset until this followed the rest
pages: list = []


def paged_mreq(method, path, **kw):
    """Serve two pages of a 225-entry collection."""
    page = (kw.get("params") or {}).get("page", 1)
    pages.append(page)
    items = [{"id": f"f{i}"} for i in range(25 if page == 2 else 200)]
    return {"items": items, "total": 225, "total_pages": 2, "page": page}


mealie_ctx.mreq = paged_mreq
assert len(mealie_ctx.mget("/foods")) == 225, "second page not followed"
assert pages == [1, 2], pages
pages.clear()
# a caller driving pagination itself keeps control (build_index does)
assert len(mealie_ctx.mget("/foods", page=1)) == 200
assert pages == [1], pages

foods = [{"id": "f-1", "name": "Flour", "aliases": []},
         {"id": "f-2", "name": "Wheat flour",
          "aliases": [{"name": "Type 550"}]}]
mealie_ctx._TAKEN.clear()
mealie_ctx._TAKEN["foods"] = foods
assert mealie_ctx.taken("foods", "f-1", {"name": "wheat FLOUR "}) == "wheat flour"
assert mealie_ctx.taken("foods", "f-1", {"aliases": [{"name": "Type 550"}]})
assert mealie_ctx.taken("foods", "f-2", {"name": "Wheat flour"}) is None  # itself
assert mealie_ctx.taken("foods", "f-1", {"name": "Rye flour"}) is None
# an object an earlier merge removes does not hold its name any more: taking
# the loser's name over as an alias is what the rules ask for
assert mealie_ctx.taken("foods", "f-1", {"aliases": [{"name": "Wheat flour"}]},
                        ignore={"f-2"}) is None

with tempfile.TemporaryDirectory() as tmp:
    plan = os.path.join(tmp, "actions.json")
    with open(plan, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"actions": [
            {"op": "update_food",
             "payload": {"id": "f-1", "name": "Wheat flour"}}]}))
    try:
        mealie_ctx.cmd_apply(
            types.SimpleNamespace(file=plan, slug=None, dry_run=False))
        raise AssertionError("a rename into an existing name did not abort")
    except SystemExit as e:
        assert "Merge" in str(e), e

# 12c. A patch that shortens a list field is a deletion: Mealie replaces the
#      field instead of merging, so the guard stops it before the write.
def run_apply(actions, mreq, tmp, **kw):
    """Run cmd_apply against a fake instance in a temporary directory.

    Args:
        actions: The action list, as it would sit in actions.json.
        mreq: Replacement for mealie_ctx.mreq.
        tmp: Directory for the plan, the index and the changelog.
        **kw: Overrides for the parsed arguments, e.g. dry_run.

    Returns:
        The changelog as a list of decoded records.
    """
    plan = os.path.join(tmp, "actions.json")
    with open(plan, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"actions": actions}))
    mealie_ctx.mreq = mreq
    mealie_ctx.INDEX = kw.pop("index", os.path.join(tmp, "no-index.json"))
    mealie_ctx.CHANGELOG = os.path.join(tmp, "changelog.jsonl")
    args = {"file": plan, "slug": None, "dry_run": False, **kw}
    mealie_ctx.cmd_apply(types.SimpleNamespace(**args))
    if not os.path.exists(mealie_ctx.CHANGELOG):
        return []
    return [json.loads(x) for x in
            open(mealie_ctx.CHANGELOG, encoding="utf-8")]


def three_line_recipe(method, path, **kw):
    """Answer every GET with a recipe of three ingredient lines."""
    calls.append((method, path))
    return {"slug": "curry", "recipeIngredient": [{"a": 1}, {"a": 2}, {"a": 3}]}


shrink = [{"op": "patch_recipe",
           "payload": {"slug": "curry", "recipeIngredient": [{"a": 1}]}}]
with tempfile.TemporaryDirectory() as tmp:
    calls = []
    try:
        run_apply(shrink, three_line_recipe, tmp)
        raise AssertionError("a shortening patch_recipe did not abort")
    except SystemExit as e:
        assert "recipeIngredient" in str(e) and "deleted" in str(e), e
    assert not [m for m, _ in calls if m != "GET"], calls   # nothing was written

# ... unless the plan says the removal is meant.
with tempfile.TemporaryDirectory() as tmp:
    calls = []
    logged = run_apply([{**shrink[0], "replace": True}], three_line_recipe, tmp)
    assert ("PATCH", "/recipes/curry") in calls, calls
    assert len(logged[0]["before"]["recipeIngredient"]) == 3, logged

# 12d. The same guards run under --dry-run. Without a connection the
#      structural checks still pass and what could not be checked is named.
def offline(method, path, **kw):
    """Fail the way fetch() does when the instance is unreachable."""
    raise mealie_ctx.RequestError("connection refused")


with tempfile.TemporaryDirectory() as tmp:
    assert run_apply(shrink, offline, tmp, dry_run=True) == []   # nothing logged

# 12d-2. Mealie ignores the pre-2.0 cookbook filter keys instead of refusing
#        them, which would leave a cookbook matching every recipe.
legacy_cookbook = [{"op": "create_cookbook",
                    "payload": {"name": "Quick", "tags": ["t-quick"],
                                "requireAllTags": True}}]
with tempfile.TemporaryDirectory() as tmp:
    calls = []
    try:
        run_apply(legacy_cookbook, three_line_recipe, tmp, dry_run=True)
        raise AssertionError("a pre-2.0 cookbook payload did not abort")
    except SystemExit as e:
        assert "queryFilterString" in str(e) and "tags" in str(e), e
    assert not [m for m, _ in calls if m != "GET"], calls   # nothing was written

# 12d-2b. Same class of failure on an ingredient line: Mealie answers 200 to
#         a flat foodId, stores null, and the line loses its middle.
def one_line_recipe(method, path, **kw):
    """Answer every GET with a recipe of one ingredient line."""
    calls.append((method, path))
    return {"slug": "curry", "recipeIngredient": [{"a": 1}]}


for ing, expect in (
        ({"quantity": 80, "foodId": "f-1"}, "foodId"),
        ({"quantity": 80, "unitId": "u-1"}, "unitId"),
        ({"quantity": 80, "food": "Milk"}, "str"),
        ({"quantity": 80, "food": {"name": "Milk"}}, "without an id")):
    with tempfile.TemporaryDirectory() as tmp:
        calls = []
        try:
            run_apply([{"op": "patch_recipe",
                        "payload": {"slug": "curry",
                                    "recipeIngredient": [ing]}}],
                      one_line_recipe, tmp, dry_run=True)
            raise AssertionError(f"a dropped ingredient shape did not abort: {ing}")
        except SystemExit as e:
            assert expect in str(e), (ing, e)
        assert not [m for m, _ in calls if m != "GET"], calls  # nothing written

# ... and the documented shape passes, unit omitted where there is none.
with tempfile.TemporaryDirectory() as tmp:
    calls = []
    good = [{"quantity": 80, "note": "heated",
             "unit": {"id": "u-1", "name": "Milliliter"},
             "food": {"id": "f-1", "name": "Milk"}},
            {"quantity": 2, "food": {"id": "f-2", "name": "Egg"}}]
    logged = run_apply([{"op": "patch_recipe", "replace": True,
                         "payload": {"slug": "curry",
                                     "recipeIngredient": good}}],
                       one_line_recipe, tmp)
    assert ("PATCH", "/recipes/curry") in calls, calls
    assert logged[0]["payload"]["recipeIngredient"] == good, logged

# 12d-3. The current shape writes, and to the household path - cookbooks
#        moved off the group in Mealie 2.0.
filtered = [{"op": "create_cookbook",
             "payload": {"name": "Quick", "description": "Weeknights.",
                         "queryFilterString": 'tags.name IN ["Quick"]'}}]
with tempfile.TemporaryDirectory() as tmp:
    calls = []

    def created(method, path, **kw):
        """Answer a create with an id, recording the path it was sent to."""
        calls.append((method, path))
        return {"id": "cb-1"}

    logged = run_apply(filtered, created, tmp)
    assert ("POST", "/households/cookbooks") in calls, calls
    assert logged[0]["payload"]["queryFilterString"], logged

# 12d-4. Rules that can be checked mechanically are checked, not left to the
#        prompt: display, two foods on one line, a cookbook without a filter
#        or with more conditions than anyone maintains.
warned = mealie_ctx.lint_actions([
    {"op": "patch_recipe",
     "payload": {"slug": "curry", "recipeIngredient": [
         {"quantity": 500, "display": "500 g flour",
          "food": {"id": "f-1", "name": "flour"}},
         {"quantity": 1, "food": {"id": "f-2", "name": "salt and pepper"}}]}},
    {"op": "create_cookbook", "payload": {"name": "Everything",
                                          "queryFilterString": ""}},
    {"op": "create_cookbook",
     "payload": {"name": "Narrow", "queryFilterString":
                 'tags.name IN ["a"] AND rating > 3 OR tools.name IN ["b"] '
                 'AND lastMade = null'}}])
messages = " | ".join(m for _, m in warned)
assert not [lvl for lvl, _ in warned if lvl != "WARN"], warned
assert "display" in messages and "line 1" in messages, messages
assert "two foods" in messages and "line 2" in messages, messages
assert "matches every recipe" in messages, messages
assert "4 conditions" in messages, messages

# ... and a filter of three conditions, or an update leaving it alone, is fine.
assert mealie_ctx.lint_actions([
    {"op": "create_cookbook", "payload": {"name": "Fine", "queryFilterString":
                                          'tags.name IN ["a"] AND rating > 3'}},
    {"op": "update_cookbook", "payload": {"id": "cb-1", "name": "Renamed"}},
    {"op": "patch_recipe", "payload": {"slug": "curry", "recipeIngredient": [
        {"quantity": 1, "food": {"id": "f-1", "name": "andouille"}}]}},
]) == [], "a clean plan warned"

# 12d-4b. The caps the references state, checked where a plan can still be
#         changed rather than in the audit after the fact.
warned = mealie_ctx.lint_actions([
    {"op": "patch_recipe",
     "payload": {"slug": "curry", "name": "T" + "a" * 60,
                 "notes": [{"title": "Storage", "text": "x" * 401}]}},
    {"op": "create_tool", "payload": {"name": "Saucepan"}}])
messages = " | ".join(m for _, m in warned)
assert "name over 60" in messages, messages
assert "notes over 400" in messages and "Storage" in messages, messages
assert "gating test" in messages, messages

# ... at the cap, nothing is said.
assert mealie_ctx.lint_actions([
    {"op": "patch_recipe",
     "payload": {"slug": "curry", "name": "a" * 60,
                 "notes": [{"title": "Storage", "text": "x" * 400}]}},
    {"op": "create_tool", "payload": {"name": "Pasta Machine"}},
]) == [], "a plan at the cap warned"

# 12d-4c. The caps live in lint.json, the references state them in prose, and
#         nothing but this test keeps the two from drifting apart.
WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 8: "eight"}
CAPS = (("maxTags", "organizers.md", "{} tags"),
        ("maxCategories", "organizers.md", "{} categories"),
        ("maxTools", "organizers.md", "{} tools"),
        ("maxNotes", "recipes.md", "{} notes"),
        ("noteTextMax", "recipes.md", "{} characters"),
        ("recipeNameMax", "recipes.md", "{} characters"),
        ("foodDescriptionMax", "foods.md", "{} characters"),
        ("cookbookMaxConditions", "cookbooks.md", "{} conditions"))
lint_en = json.load(open("skill/data/en/lint.json", encoding="utf-8"))
for key, ref, phrase in CAPS:
    value = lint_en[key]
    # the references wrap at 76 columns, so the phrase can straddle a newline
    prose = " ".join(open(f"skill/references/{ref}", encoding="utf-8").read().split())
    wanted = {phrase.format(value), phrase.format(WORDS.get(value, value))}
    assert any(w in prose for w in wanted), (
        f"{key} is {value} in lint.json, and {ref} says none of {wanted}. "
        "A cap the prompt and the dry run disagree on is worse than either.")

# 12d-5. originalText is the evidence a parse error is proved against, so a
#        patch that would replace it aborts - by referenceId, not by position.
def parsed_recipe(method, path, **kw):
    """Answer every GET with a recipe whose lines carry their imported text."""
    calls.append((method, path))
    return {"slug": "curry", "recipeIngredient": [
        {"referenceId": "r-1", "originalText": "500 g flour"},
        {"referenceId": "r-2", "originalText": "2 eggs"}]}


rewrite = [{"op": "patch_recipe", "payload": {"slug": "curry",
            "recipeIngredient": [
                {"referenceId": "r-1", "originalText": "flour, 500 g",
                 "food": {"id": "f-1", "name": "flour"}},
                {"referenceId": "r-2", "originalText": "2 eggs"}]}}]
with tempfile.TemporaryDirectory() as tmp:
    calls = []
    try:
        run_apply(rewrite, parsed_recipe, tmp)
        raise AssertionError("an overwritten originalText did not abort")
    except SystemExit as e:
        assert "originalText" in str(e) and "line 1" in str(e), e
    assert not [m for m, _ in calls if m != "GET"], calls   # nothing written

# ... while filling an empty one, and reordering lines that keep theirs, pass.
def half_parsed(method, path, **kw):
    """Answer with one line whose originalText was never filled."""
    calls.append((method, path))
    return {"slug": "curry", "recipeIngredient": [
        {"referenceId": "r-1", "originalText": ""},
        {"referenceId": "r-2", "originalText": "2 eggs"}]}


with tempfile.TemporaryDirectory() as tmp:
    calls = []
    swapped = [{"op": "patch_recipe", "payload": {"slug": "curry",
                "recipeIngredient": [
                    {"referenceId": "r-2", "originalText": "2 eggs"},
                    {"referenceId": "r-1", "originalText": "500 g flour"}]}}]
    run_apply(swapped, half_parsed, tmp)
    assert ("PATCH", "/recipes/curry") in calls, calls

# 12e. A merge is verified by reading the affected recipes back: Mealie
#      answers a merge that lost references exactly like one that worked.
with tempfile.TemporaryDirectory() as tmp:
    index = os.path.join(tmp, "index.json")
    with open(index, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"built": 0, "failed": [], "recipes": [
            {"slug": "curry", "foods": ["f-old"], "units": [], "tags": [],
             "tools": [], "categories": []}]}))

    def stale_merge(method, path, **kw):
        """Serve the source food, accept the merge, and leave the recipe as is."""
        calls.append((method, path))
        if path.startswith("/recipes/"):
            return {"slug": "curry",
                    "recipeIngredient": [{"food": {"id": "f-old"}}]}
        return {"id": "f-old", "name": "Tomatoes"}

    calls = []
    try:
        run_apply([{"op": "merge_food",
                    "payload": {"from": "f-old", "to": "f-new"}}],
                  stale_merge, tmp, index=index)
        raise AssertionError("an unverified merge did not abort")
    except SystemExit as e:
        assert "still reference the source" in str(e), e
    # the loser's record is in the changelog before the merge runs
    logged = [json.loads(x) for x in
              open(mealie_ctx.CHANGELOG, encoding="utf-8")]
    assert logged[0]["before"]["source"]["name"] == "Tomatoes", logged

# 12f. A failure mid-run reports how far it got instead of unwinding blindly.
with tempfile.TemporaryDirectory() as tmp:
    def die_on_second(method, path, **kw):
        """Answer the first recipe, fail on the second."""
        calls.append((method, path))
        if path.endswith("/pumpkin-soup"):
            raise mealie_ctx.HTTPError("500", response=None)
        return {"slug": "curry"}

    calls = []
    try:
        run_apply([{"op": "patch_recipe",
                    "payload": {"slug": "curry", "totalTime": "PT30M"}},
                   {"op": "patch_recipe",
                    "payload": {"slug": "pumpkin-soup", "totalTime": "PT20M"}}],
                  die_on_second, tmp)
        raise AssertionError("a failing write did not abort the run")
    except SystemExit as e:
        assert e.code == 1, e
    logged = [json.loads(x) for x in
              open(mealie_ctx.CHANGELOG, encoding="utf-8")]
    assert [r["target"]["slug"] for r in logged] == ["curry"], logged

# 12g. convert: the density table decides, and nothing is estimated.
assert mealie_ctx.parse_amount("1 1/2 cups flour")[0] == 1.5
assert mealie_ctx.parse_amount("½ cup sugar")[0] == 0.5
assert mealie_ctx.parse_amount("2-3 cups rice")[0] == 2      # a range: the lower
assert mealie_ctx.parse_amount("a pinch of salt")[0] is None
assert mealie_ctx.match_unit("cups flour", {"cup": ["cup", "cups"]}) == (
    "cup", "flour")
assert mealie_ctx.match_unit("instant yeast", {"inch": ["in"]})[0] is None

conv = mealie_ctx.load_data("conversions.json", "en")
# 8 oz: step 10 stays inside the 2 % limit, 1 oz takes the rules' own figure
assert mealie_ctx.convert_line("8 oz", conv)["text"] == "230 g"
assert mealie_ctx.convert_line("1 oz", conv)["text"] == "28 g"
assert mealie_ctx.convert_line("1 cup plain flour", conv)["text"] == \
    "120 g plain flour"
assert mealie_ctx.convert_line("1 cup honey", conv)["text"] == "340 g honey"
assert mealie_ctx.convert_line("1 cup water", conv)["text"] == "240 ml water"
assert mealie_ctx.convert_line("9 inch", conv)["text"] == "23 cm"
assert mealie_ctx.convert_line("350 F", conv)["text"] == "175 °C"
assert mealie_ctx.convert_line("350 F", conv, fan=True)["text"] == \
    "175 °C (155 °C fan)"
# every conversion carries the note that makes it checkable and stops a
# second pass converting it again
assert mealie_ctx.convert_line("1 cup plain flour", conv)["note"] == \
    "Original: 1 cup plain flour"
# a food the table does not know is left alone, never estimated
assert "review" in mealie_ctx.convert_line("1 cup quinoa", conv)
# tbsp and tsp are metrically defined, so they are not converted at all
assert "keep" in mealie_ctx.convert_line("2 tbsp olive oil", conv)
# the German pack converts German food names
de = mealie_ctx.load_data("conversions.json", "de")
assert mealie_ctx.convert_line("1 Tasse Mehl", de)["text"] == "120 g Mehl"

# 12h. The plan lint catches the slips the rule set names, and only a
#      non-metric unit is fatal.
found = mealie_ctx.lint_actions([
    {"op": "create_unit", "payload": {"name": "cup", "abbreviation": "c"}},
    {"op": "create_food", "payload": {"name": "Cumin"}},
    {"op": "create_tag", "payload": {"name": "quick and easy"}},
    {"op": "create_label", "payload": {"name": "Spices", "color": "#959595"}},
    {"op": "patch_recipe",
     "payload": {"slug": "curry", "notes": [{"title": "Info", "text": "x"}]}},
], "en")
levels = {level for level, _ in found}
assert levels == {"ERROR", "WARN"}, found
assert sum(1 for level, _ in found if level == "ERROR") == 1, found
assert any("not metric" in m for _, m in found), found
assert any("no label" in m for _, m in found), found
assert any("two concepts" in m for _, m in found), found
assert any("default colour" in m for _, m in found), found
assert any("vocabulary" in m for _, m in found), found
assert mealie_ctx.lint_actions(
    [{"op": "create_food",
      "payload": {"name": "cumin", "labelId": "l1", "description": "Seed.",
                  "aliases": [{"name": "jeera"}]}}], "en") == []

# a plan that creates a non-metric unit is refused outright
with tempfile.TemporaryDirectory() as tmp:
    try:
        run_apply([{"op": "create_unit", "payload": {"name": "cup"}}],
                  fake_mreq, tmp, dry_run=True)
        raise AssertionError("a non-metric unit did not abort the plan")
    except SystemExit as e:
        assert "non-negotiable" in str(e), e

# 12j. The seed packs are the fixed vocabularies of the rule set, and they
#      have to survive the rule set's own lint.
for lang, count in (("en", 25), ("de", 29)):
    labels = mealie_ctx.load_data("labels.json", lang)
    assert len(labels["labels"]) == 29, lang
    assert len({x["color"] for x in labels["labels"]}) == 29, lang
    assert sorted(labels["shopOrder"]) == sorted(
        x["name"] for x in labels["labels"]), lang
    assert len(mealie_ctx.load_data("units.json", lang)["units"]) == count

    seeded, skipped = mealie_ctx.seed_actions("labels", lang)
    assert len(seeded) == 29 and not skipped, lang
    units, _ = mealie_ctx.seed_actions("units", lang)
    problems = [(lvl, m) for lvl, m in
                mealie_ctx.lint_actions(seeded + units, lang)
                if lvl == "ERROR"]
    assert not problems, problems
    # exactly one warning survives, and it is the documented ambiguity
    warns = [m for lvl, m in mealie_ctx.lint_actions(units, lang)
             if lvl == "WARN"]
    assert all("stick" in m.lower() for m in warns), warns

# what the instance already holds is skipped, by name and by alias
existing = [{"name": "Vegetables"}]
seeded, skipped = mealie_ctx.seed_actions("labels", "en", existing)
assert len(seeded) == 28 and skipped == ["Vegetables"], skipped
seeded, skipped = mealie_ctx.seed_actions(
    "units", "en", [{"name": "Gramme", "aliases": [{"name": "gr"}]}])
assert any("gram" in s for s in skipped), skipped   # caught on the alias
assert not any(x["payload"]["name"] == "gram" for x in seeded), seeded

# 12o. Idempotency: the rule set wants a second run over a clean corpus to
#      produce zero changes, so a write whose value is already there is not
#      sent at all.
assert mealie_ctx.unchanged({"name": "Salz", "labelId": "l1"},
                            {"name": "Salz"})
assert not mealie_ctx.unchanged({"name": "Salz"}, {"name": "salz"})
assert not mealie_ctx.unchanged({}, {"labelId": "l1"})

with tempfile.TemporaryDirectory() as tmp:
    def already_set(method, path, **kw):
        """Answer every GET with the value the plan wants to write."""
        calls.append((method, path))
        return {"id": "f-1", "name": "Salz", "labelId": "l1",
                "slug": "curry", "totalTime": "PT30M"}

    idempotent = [{"op": "update_food",
                   "payload": {"id": "f-1", "labelId": "l1"}},
                  {"op": "patch_recipe",
                   "payload": {"slug": "curry", "totalTime": "PT30M"}}]
    calls = []
    logged = run_apply(idempotent, already_set, tmp)
    assert not [m for m, _ in calls if m in ("PUT", "PATCH")], calls
    assert logged == [], logged        # nothing overwritten, nothing logged

    # and the same plan against a record that differs does write
    def differs(method, path, **kw):
        """Answer every GET with a value the plan would change."""
        calls.append((method, path))
        return {"id": "f-1", "name": "Salz", "labelId": "other",
                "slug": "curry", "totalTime": "PT10M"}

    calls = []
    logged = run_apply(idempotent, differs, tmp)
    assert [m for m, _ in calls if m in ("PUT", "PATCH")], calls
    assert len(logged) == 2, logged

# a tag the recipe already carries is such a value: no PATCH, no log, and
# the counts name the tags that actually moved
with tempfile.TemporaryDirectory() as tmp:
    def tagged(method, path, **kw):
        """Serve a recipe that already carries the tag the plan adds."""
        calls.append((method, path))
        return {"id": "r-1", "slug": "curry",
                "tags": [{"id": "t-1", "name": "quick"}]}

    calls = []
    retag = [{"op": "retag_recipe",
              "payload": {"slug": "curry", "kind": "tags", "add": ["t-1"]}}]
    logged = run_apply(retag, tagged, tmp)
    assert not [m for m, _ in calls if m == "PATCH"], calls
    assert logged == [], logged

    calls = []
    logged = run_apply([{"op": "retag_recipe",
                         "payload": {"slug": "curry", "kind": "tags",
                                     "remove": ["t-1"]}}], tagged, tmp)
    assert [m for m, _ in calls if m == "PATCH"], calls
    assert len(logged) == 1, logged

# 12p. Aliases are objects in Mealie; a list of strings is the obvious way
#      to write them and would be dropped silently, so it is converted.
with tempfile.TemporaryDirectory() as tmp:
    def creating(method, path, **kw):
        """Record the payload every write carries."""
        calls.append((method, path, kw.get("json")))
        return {"id": "f-1", "name": "salt"}

    calls = []
    run_apply([{"op": "create_food",
                "payload": {"name": "salt", "aliases": ["sea salt"]}}],
              creating, tmp)
    assert calls[0][2]["aliases"] == [{"name": "sea salt"}], calls

# 12q. A reference that points nowhere is caught by the dry run, before the
#      first write - not halfway through the real one.
with tempfile.TemporaryDirectory() as tmp:
    try:
        run_apply([{"op": "create_food",
                    "payload": {"name": "salt", "labelId": "$ref:missing"}}],
                  creating, tmp, dry_run=True)
        raise AssertionError("a dangling $ref passed the dry run")
    except SystemExit as e:
        assert "$ref:missing" in str(e), e

# 12r. Mealie answers a failed image download with 200 and sets the token
#      anyway, so the stored file decides whether set_image worked.
with tempfile.TemporaryDirectory() as tmp:
    def imaged(method, path, **kw):
        """Answer the recipe read and the image POST."""
        calls.append((method, path))
        return {"id": "r-1", "slug": "curry"}

    calls = []
    image = [{"op": "set_image",
              "payload": {"slug": "curry", "url": "https://e.example/1.jpg"}}]
    mealie_ctx.image_stored = lambda recipe_id: False
    try:
        run_apply(image, imaged, tmp)
        raise AssertionError("set_image did not abort on a failed download")
    except SystemExit as e:
        assert "stored no image" in str(e), e

    mealie_ctx.image_stored = lambda recipe_id: True
    logged = run_apply(image, imaged, tmp)
    assert logged[-1]["op"] == "set_image", logged

# 12m. delete_food is not a merge: it strips the food from every recipe that
#      used it, so it is refused while anything still references it.
with tempfile.TemporaryDirectory() as tmp:
    index = os.path.join(tmp, "index.json")
    with open(index, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"built": 0, "version": mealie_ctx.INDEX_VERSION,
                             "failed": [], "recipes": [
            {"slug": "curry", "foods": ["f-used"], "units": [], "tags": [],
             "tools": [], "categories": []}]}))

    def deleting(method, path, **kw):
        """Serve the object being deleted and record the call."""
        calls.append((method, path))
        return {"id": path.rsplit("/", 1)[-1], "name": "Test artefact"}

    calls = []
    try:
        run_apply([{"op": "delete_food", "payload": {"id": "f-used"}}],
                  deleting, tmp, index=index)
        raise AssertionError("deleting a referenced food did not abort")
    except SystemExit as e:
        assert "still use it" in str(e) and "curry" in str(e), e
    assert not calls, calls                       # aborted before any request

    # an orphan goes, and the record it deleted is in the changelog
    calls = []
    logged = run_apply([{"op": "delete_food", "payload": {"id": "f-orphan"}}],
                       deleting, tmp, index=index)
    assert ("DELETE", "/foods/f-orphan") in calls, calls
    assert logged[0]["before"]["name"] == "Test artefact", logged

    # without an index there is nothing to check against, so it refuses
    try:
        run_apply([{"op": "delete_unit", "payload": {"id": "u-1"}}],
                  deleting, tmp)
        raise AssertionError("deleting without an index did not abort")
    except SystemExit as e:
        assert "index" in str(e), e

    # the index predates the plan: a merge moves curry onto the orphan, so
    # deleting the orphan in the same plan would strip it from curry
    def write_index():
        """Put the index back; every writing run discards it."""
        with open(index, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"built": 0, "version": mealie_ctx.INDEX_VERSION,
                                 "failed": [], "recipes": [
                {"slug": "curry", "foods": ["f-used"], "units": [], "tags": [],
                 "tools": [], "categories": []}]}))

    write_index()
    calls = []
    try:
        run_apply([{"op": "merge_food",
                    "payload": {"from": "f-used", "to": "f-orphan"}},
                   {"op": "delete_food", "payload": {"id": "f-orphan"}}],
                  deleting, tmp, index=index, dry_run=True)
        raise AssertionError("deleting the survivor of a merge did not abort")
    except SystemExit as e:
        assert "survivor" in str(e), e

    # a delete that times out may still have run: its record is already there
    def timing_out(method, path, **kw):
        """Serve the object, then time out on the DELETE."""
        if method == "DELETE":
            raise mealie_ctx.Timeout("timed out")
        return deleting(method, path, **kw)

    os.remove(os.path.join(tmp, "changelog.jsonl"))
    write_index()
    try:
        run_apply([{"op": "delete_food", "payload": {"id": "f-orphan"}}],
                  timing_out, tmp, index=index)
        raise AssertionError("a timed-out delete did not abort the run")
    except SystemExit:
        pass
    logged = [json.loads(x) for x in
              open(mealie_ctx.CHANGELOG, encoding="utf-8")]
    assert logged[0]["before"]["name"] == "Test artefact", logged
    # and the run that aborted took the index with it
    assert not os.path.exists(index), "an aborted run left its index behind"

# 12s. A second patch on a recipe the first one renamed follows the new slug.
with tempfile.TemporaryDirectory() as tmp:
    calls = []
    run_apply([{"op": "patch_recipe",
                "payload": {"slug": "lentil-curry", "name": "Red lentil curry"}},
               {"op": "patch_recipe",
                "payload": {"slug": "lentil-curry", "totalTime": "PT30M"}}],
              fake_mreq, tmp)
    writes = [p for m, p in calls if m == "PATCH"]
    assert writes == ["/recipes/lentil-curry", "/recipes/red-lentil-curry"], calls

# labels are organizers to this format; an unknown kind is named, not a
# KeyError halfway through the run
with tempfile.TemporaryDirectory() as tmp:
    calls = []
    run_apply([{"op": "update_organizer",
                "payload": {"kind": "labels", "id": "l1",
                            "color": "#43A047"}}], deleting, tmp)
    assert ("PUT", "/groups/labels/l1") in calls, calls
    try:
        run_apply([{"op": "delete_organizer",
                    "payload": {"kind": "recipes", "id": "x"}}],
                  deleting, tmp)
        raise AssertionError("an unknown organizer kind did not abort")
    except SystemExit as e:
        assert "unknown kind" in str(e), e

# 12l. Audit metrics: the findings the rule set calls hard errors.
foods = [{"id": "f1", "name": "lentils", "aliases": [{"name": "puy"}]},
         {"id": "f2", "name": "Tomato", "pluralName": "Tomatoes",
          "aliases": [{"name": "PUY"}]},
         {"id": "f3", "name": "tomatoes", "aliases": []}]
clash = mealie_ctx.alias_collisions(foods)
assert clash["puy"] == ["Tomato", "lentils"], clash      # case-insensitive
assert clash["tomatoes"] == ["Tomato", "tomatoes"], clash  # name vs plural
assert "lentils" not in clash

units = [{"id": "u1", "name": "litre", "abbreviation": "l"},
         {"id": "u2", "name": "leaf", "abbreviation": "L"},
         {"id": "u3", "name": "gram", "abbreviation": "g"}]
assert mealie_ctx.abbrev_collisions(units) == {"l": ["leaf", "litre"]}

conv = mealie_ctx.load_data("conversions.json", "en")
bad = mealie_ctx.non_metric(
    [{"id": "u1", "name": "cup"}, {"id": "u2", "name": "Ounces"},
     {"id": "u3", "name": "gram"}, {"id": "u4", "name": "tin"}], conv)
assert [u["name"] for u in bad] == ["cup", "Ounces"], bad
assert mealie_ctx._share(13, 16) == "13 (81 %)"
assert mealie_ctx._share(0, 0) == "0"

# an index written before the current fields is rebuilt, not audited blind
with tempfile.TemporaryDirectory() as tmp:
    mealie_ctx.INDEX = os.path.join(tmp, ".mealie_index.json")
    with open(mealie_ctx.INDEX, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"built": 0, "recipes": [], "failed": []}))
    rebuilt = {"n": 0}

    def fake_build():
        """Stand in for build_index and count the calls."""
        rebuilt["n"] += 1
        return {"built": 1, "version": mealie_ctx.INDEX_VERSION,
                "recipes": [], "failed": []}

    real_build, mealie_ctx.build_index = mealie_ctx.build_index, fake_build
    mealie_ctx.load_index()                       # no version: rebuilds
    assert rebuilt["n"] == 1
    with open(mealie_ctx.INDEX, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"built": 0, "version": mealie_ctx.INDEX_VERSION,
                             "recipes": [], "failed": []}))
    mealie_ctx.load_index()                       # current version: kept
    assert rebuilt["n"] == 1
    mealie_ctx.build_index = real_build

# 12k. House rules: a decision nobody wrote down is remade differently next
#      month, so the file is the record and the tool never rewrites it.
with tempfile.TemporaryDirectory() as tmp:
    mealie_ctx.HOUSE_FILE = os.path.join(tmp, ".mealie.rules.json")
    assert mealie_ctx.read_house() is None
    assert mealie_ctx.house_line() is None
    mealie_ctx.cmd_rules(types.SimpleNamespace(init=True, force=False,
                                               lang="en"))
    house = mealie_ctx.read_house()
    assert house["locale"] == "en-GB" and house["categoryAxis"] == "dish type"
    assert house["defaultResolutions"]["pepper"] == "black pepper [ground]"
    assert "locale=en-GB" in mealie_ctx.house_line()
    try:
        mealie_ctx.cmd_rules(types.SimpleNamespace(init=True, force=False,
                                                   lang="en"))
        raise AssertionError("init overwrote an existing house file")
    except SystemExit as e:
        assert "--force" in str(e), e
    de = mealie_ctx.load_data("house.json", "de")
    assert de["defaultResolutions"]["Pfeffer"] == "schwarzer Pfeffer [gemahlen]"

# 12i. The data the script reads ships with it: it resolves ../data from its
#      own location, so the two stay siblings in every target layout.
with tempfile.TemporaryDirectory() as tmp:
    for target, script in (
            ("claude-code", ".claude/skills/mealie/scripts/mealie_ctx.py"),
            ("cursor", "mealie/scripts/mealie_ctx.py"),
            ("agents-md", "mealie/scripts/mealie_ctx.py")):
        built = build.build_target(target, tmp)
        beside = os.path.join(os.path.dirname(os.path.join(built, script)),
                              "..", "data", "en", "conversions.json")
        assert os.path.exists(os.path.normpath(beside)), target

# 12j. The release stamp reaches the script in every layout, and a build
#      without --version stays recognisable as one from a clone.
assert 'VERSION = "dev"' in build.script_text()
assert 'VERSION = "v1.2.3"' in build.script_text("v1.2.3")
with tempfile.TemporaryDirectory() as tmp:
    for target, script in (
            ("claude-code", ".claude/skills/mealie/scripts/mealie_ctx.py"),
            ("antigravity", ".agents/skills/mealie/scripts/mealie_ctx.py"),
            ("cursor", "mealie/scripts/mealie_ctx.py"),
            ("agents-md", "mealie/scripts/mealie_ctx.py")):
        built = build.build_target(target, tmp, version="v1.2.3")
        with open(os.path.join(built, script), encoding="utf-8") as f:
            assert 'VERSION = "v1.2.3"' in f.read(), target

# 12n. The standalone frontend: every mode has a prompt, every prompt a
#      mode, and no rendered prompt tells the model to run a tool it has
#      no access to.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "standalone"))
optimize_src = open(os.path.join("standalone", "optimize.py"),
                    encoding="utf-8").read()
prompts = set(re.findall(r'"(\w+)": "([\w.]+\.md)"', optimize_src))
mapped = {ref for _, ref in prompts}
for ref, _ in build.MODES:
    if ref in ("actions.md", "mcp.md"):
        continue                                  # not modes of the frontend
    assert ref in mapped, f"{ref} has no standalone prompt"
# every mode of the CLI resolves to a prompt, and units gets its own -
# it ran on the foods prompt until units.md existed
choices = re.search(r"choices=\[(.*?)\]", optimize_src, re.DOTALL)
assert choices, "optimize.py has no mode list"
cli = set(choices.group(1)
          .replace('"', "").replace("\n", " ").replace(" ", "").split(","))
by_mode = dict(prompts)
for mode in cli - {""}:
    assert mode in by_mode, f"CLI mode {mode} has no prompt"
assert by_mode["units"] == "units.md", by_mode

for ref, _ in build.MODES:
    raw = build._read("references", ref)
    # a standalone replacement may name a command on purpose (test 7); what
    # must not survive is a tool line the agent-only text left behind
    deliberate = {build.set_language(m.group(1), "X")
            for m in (build.RE_STANDALONE.match(line)
                      for line in raw.splitlines()) if m}
    rendered = build.render_standalone(raw, "X")
    for line in rendered.splitlines():
        words = line.split()
        assert not (line.startswith("    ") and words
                    and words[0] in build.TOOL_WORDS
                    and line not in deliberate), (ref, line)
# the density figures survive into the standalone prompt, which has no
# convert command to fall back on
units_prompt = build.render_standalone(build._read("references", "units.md"))
assert "plain flour 120 g" in units_prompt
assert "Never estimate a density." in units_prompt

# 13. AGENTS.md carries a pointer, not the router: the block is what every
#     session pays for, so it stays small and names the file to read.
block = build.agents_md_block("X")
assert len(block) < 800, len(block)
assert build.ROUTER_FILE in block
assert "## Pick a mode" not in block                 # the router itself is not
assert build.LANG_TOKEN not in block
router = build.agents_md_router("X")
assert "## Pick a mode" in router                    # ... it is here
assert "mealie/references/recipes.md" in router      # paths rewritten
assert build.LANG_TOKEN not in router

# 14. Credentials: the mcp-mealie names work, the canonical ones outrank them.
parsed = mealie_ctx.parse_env(
    "MEALIE_BASE_URL=https://mcp.example\nMEALIE_API_KEY=mcp-token\n")
assert parsed == {"MEALIE_URL": "https://mcp.example",
                  "MEALIE_TOKEN": "mcp-token"}, parsed
parsed = mealie_ctx.parse_env(
    "MEALIE_BASE_URL=https://mcp.example\nMEALIE_URL=https://own.example\n")
assert parsed["MEALIE_URL"] == "https://own.example", parsed

# 15. build_index: one unreadable recipe costs that recipe, not the index.
broken = {"pages": 0}


def fake_mget(path, **params):
    """Serve two recipes, one of which the instance cannot render.

    Args:
        path: Path below /api.
        **params: Query parameters; page drives the pagination.

    Returns:
        The recipe list for the collection, a recipe for a detail path.

    Raises:
        HTTPError: 500 for the recipe that fails to serialize.
    """
    if path == mealie_ctx.EP["recipes"]:
        broken["pages"] += 1
        if broken["pages"] > 1:
            return []
        return [{"slug": "good"}, {"slug": "bad"}]
    if path.endswith("/bad"):
        response = types.SimpleNamespace(status_code=500)
        raise mealie_ctx.HTTPError("500", response=response)
    return {"slug": "good", "name": "Good", "recipeIngredient": [],
            "recipeInstructions": [], "description": "x"}


with tempfile.TemporaryDirectory() as tmp:
    mealie_ctx.mget = fake_mget
    mealie_ctx.INDEX = os.path.join(tmp, ".mealie_index.json")
    idx = mealie_ctx.build_index()

assert [r["slug"] for r in idx["recipes"]] == ["good"], idx["recipes"]
assert idx["failed"] == ["bad"], idx["failed"]


# 16. fetch(): the HTTP client the skill ships with. Against a real socket,
#     because the parts worth testing are the ones urllib decides - a 4xx
#     answer, a query string, a body, an unreachable host.
class _Handler(http.server.BaseHTTPRequestHandler):
    """Answer the handful of shapes the test asks for."""

    def log_message(self, fmt, *a):
        """Keep the test output clean.

        Args:
            fmt: Format string.
            *a: Format arguments.
        """

    def _answer(self):
        """Reply according to the path, echoing query and body."""
        if self.path.startswith("/gone"):
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b'{"detail":"nope"}')
            return
        n = int(self.headers.get("Content-Length") or 0)
        body = json.dumps({"path": self.path,
                           "method": self.command,
                           "agent": self.headers.get("User-Agent"),
                           "body": self.rfile.read(n).decode()}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_HEAD = do_POST = do_PATCH = _answer


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
root = f"http://127.0.0.1:{srv.server_address[1]}"

r = mealie_ctx.fetch("GET", f"{root}/x", params={"perPage": 200, "q": None})
assert r.ok and r.status_code == 200, r.status_code
# None-valued parameters are dropped, the rest are encoded.
assert r.json()["path"] == "/x?perPage=200", r.json()
assert r.json()["agent"].startswith("mealie-skill/"), r.json()

r = mealie_ctx.fetch("PATCH", f"{root}/x", data=json.dumps({"a": 1}).encode())
assert r.json()["body"] == '{"a": 1}', r.json()

# A 4xx is an answer, not an exception - the caller decides when to raise.
r = mealie_ctx.fetch("GET", f"{root}/gone")
assert not r.ok and r.status_code == 404, r.status_code
assert r.json()["detail"] == "nope", r.text
try:
    r.raise_for_status()
    raise AssertionError("raise_for_status stayed quiet on a 404")
except mealie_ctx.HTTPError as e:
    assert e.response.status_code == 404, e

# stream: the status without the body, for the image check.
r = mealie_ctx.fetch("GET", f"{root}/x", stream=True)
assert r.ok and r.content == b"", r.content

srv.shutdown()
srv.server_close()

# An unreachable host and an unusable URL both arrive as ConnectError, which
# is what the link audit counts as dead.
for bad in (f"{root}/x", "not-a-url", "gopher://example.invalid"):
    try:
        mealie_ctx.fetch("GET", bad, timeout=5)
        raise AssertionError(f"no error for {bad}")
    except mealie_ctx.ConnectError:
        pass

# The skill runs wherever the agent puts it, with no install step: a
# third-party import would be a crash on someone else's machine.
for py in ("skill/scripts/mealie_ctx.py", "standalone/optimize.py"):
    src = open(py, encoding="utf-8").read()
    assert not re.search(r"^import requests", src, re.MULTILINE), py

print("ok")
