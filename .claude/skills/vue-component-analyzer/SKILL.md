---
name: vue-component-analyzer
description: Analyze Vue single-file components (.vue files, plus the composables, utils and router around them) for performance problems and code-reuse opportunities. Produces a ranked report with file:line evidence and concrete fixes, and applies changes only after the user picks which ones. Use this whenever the user wants to review, audit, analyze or look over Vue components or a Vue frontend; asks why a Vue page or view is slow, laggy, heavy or re-rendering too much; wants to know what to extract into composables or shared components; mentions copy-pasted modals, styles, helpers or markup across .vue files; or says a component has grown too big and asks how to split it. Use it even if they never say "analyze" or "optimize". Not for building new Vue features or fixing one specific known bug.
---

# Vue Component Analyzer

Find where a Vue codebase wastes rendering work or repeats itself, and present it as a ranked, evidence-backed report that the user can act on item by item.

The user gets the report first, and nothing changes until they choose what to apply. Treat their decisions as theirs to make: a refactor touching six modals is a real cost, and only they know what's worth it right now.

## Workflow

### 1. Pin down the scope

- **Specific files or folders named:** focus the report on those.
- **Otherwise:** cover the whole frontend source folder (usually `src/` or `client/src/`).
- **Scan the whole source folder either way.** Duplication and missed reuse only show up across files. A single modal can't tell you it's one of six copies.

### 2. Learn the project's conventions

Read the project's CLAUDE.md files (root and frontend folder, if present) and skim one typical component. Look for:

- the component style the project prefers (`<script setup>`, a `setup()` function, or the Options API)
- composables and utils that already exist
- design or styling rules
- who is allowed to edit `.vue` files (some projects route that through a dedicated agent)

Suggestions that fight the project's conventions get rejected, so fit them to the house style.

### 3. Run the scanner

```bash
python3 <this-skill-dir>/scripts/scan_vue.py <frontend-src-dir> --json <tmp-dir>/vue-scan.json
```

Use your scratch or temp directory for the JSON, not the repo.

- **Output:** a printed summary covering component sizes; per-file signals (index keys, functions with array work called from templates, composables called inside helpers, components used but never imported, uncleaned timers, and so on); duplicated CSS, functions and template blocks across files; eagerly imported routes; and the shared modules that are available for reuse.
- **Details:** the JSON has full location lists if you need them.
- **Requirements:** Python 3.8+, standard library only.

The scanner matches patterns. It finds candidates quickly and consistently, but it doesn't understand the code.

### 4. Verify and add judgment

Open every location you intend to report and confirm the signal is real and matters. While you read, note what it means in context:

- How big is the data? Filtering 9 forecasts is free; filtering 250 orders four times per render isn't.
- Is the index-keyed list ever reordered?
- Do the duplicated `formatDate` copies actually behave the same?

Read the targeted components in full, or for an app-wide review the largest and most central ones. Look for issues the scanner can't see: large unpaginated lists, deep reactivity on big read-only payloads, repeated data-loading patterns, watchers that should be computed, and input-driven requests without debounce.

`references/checklist.md` explains each scanner signal (how to verify it, the fix, typical impact) and lists the judgment-only checks. Read the relevant sections before writing the report.

Drop false positives quietly. Don't pad the report.

### 5. Prioritize

Rate each finding's **Impact** (High / Medium / Low) and **Effort** (S / M / L) using the rubric at the end of the checklist, then order by impact, then by lowest effort.

If you notice real bugs along the way, such as a component used but never imported or a v-if/v-for conflict, give them their own section at the top. They're the most valuable thing you can find, but they aren't optimizations.

### 6. Write the report

Use the template below.

- **Quote code as evidence.** A short excerpt is more convincing than a description.
- **Make each fix concrete enough to implement:** what to extract, what it's called, its props, slots or emits, and a brief before/after sketch.
- **Use plain language** in the takeaways. The person reading may not know what "deep reactivity" means.

### 7. Offer to apply, and wait

End by asking which IDs to apply. After the user picks:

- **Follow the project's rules for edits.** If CLAUDE.md routes `.vue` changes through a particular agent, do that.
- **Change one finding at a time** and keep behavior identical. Where copies differ and you merged them, say which variant won.
- **Verify afterwards:** build, run tests, or open the page if a browser tool is available. Report what you checked.

## Report template

```markdown
# Vue component analysis: <scope>

**Scope:** <N> components scanned in <dir>; focus: <files or "whole app">
**Top takeaways:**

- <2-4 plain-language bullets: the biggest wins and roughly what they buy>

## Bugs noticed along the way

<omit this section if there are none>
- **B1. <title>** `file:line`: <what breaks, evidence, fix>

## Findings

| ID  | Finding       | Type        | Impact | Effort | Where              |
| --- | ------------- | ----------- | ------ | ------ | ------------------ |
| P1  | <short title> | Performance | High   | S      | `Orders.vue:71`    |
| R1  | <short title> | Reuse       | Medium | M      | 6 modal components |

### P1. <title>

**Where:** `path:line` (+ other locations)
**What's happening:** <evidence, with a 1-6 line code excerpt>
**Why it matters:** <the concrete cost: work per render, bundle size, lines duplicated, copies that have drifted>
**Suggested change:** <specific fix with a short before/after sketch>
**Effort / risk:** <S/M/L, plus what could break and how to check>

<repeat for each finding: P# = performance, R# = reuse>

## Checked and fine

<things that look suspicious but don't need changing, with one line on why, e.g. "Restocking.vue's debounce and stale-request guard are already correct">

## Next step

Tell me which IDs to apply (for example "B1, P1, R2"), and I'll make those changes one at a time and verify each.
```

Keep the report proportional. Six well-supported findings beat twenty thin ones. If the scope is one small component that's in good shape, a short report saying so, with one or two optional ideas, is the right answer.
