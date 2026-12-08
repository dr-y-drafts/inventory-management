# Vue performance and reuse checklist

Use this file after running the scanner. Part 1 explains each scanner signal: what to verify and what fix to suggest. Part 2 lists things the scanner can't see, which you find by reading the code. Part 3 covers prioritizing, and what not to recommend.

## Contents

1. Scanner signals: verify and fix
2. Judgment checks (read the code)
3. Prioritizing, and what not to recommend

---

## 1. Scanner signals: verify and fix

### component-not-imported (bug)

A tag like `<PurchaseOrderModal>` appears in the template, but the component isn't imported, registered in `components: {}`, or registered globally with `app.component`. Vue renders nothing and logs "Failed to resolve component", so the feature is silently broken.

**Verify:**

- Search the repo for the file. It may not exist at all.
- Check for global registration in `main.js` or a plugin.

**Fix:** import and register the component, or remove the dead usage. Report this under "Bugs noticed along the way", not as an optimization.

### v-for-missing-key

Without a key, Vue patches list items in place. Components with internal state and inputs then show the wrong values after a reorder. Suggest a stable unique field (`id`, `sku`, `order_number`).

### v-for-index-key

An index key is equivalent to having no key when the list is reordered, filtered or prepended.

**Verify how the list behaves:**

- Static and never reordered (for example the line items of one order shown read-only): impact is Low. Mention it only because conventions may require unique keys.
- Sorted, filtered, paginated or editable: impact is Medium.
- Rows that contain stateful child components or inputs: impact is High.

**Fix:** key on a stable field. If no unique field exists, a composite such as `` `${item.sku}-${item.warehouse}` `` works.

### iteration-in-template-call, v-for-over-call

A template expression such as `{{ getOrdersByStatus('Delivered').length }}` or `v-for="f in getForecastsByTrend('up').slice(0, 5)"` re-runs on every render of the component. Any unrelated reactive change (a dropdown opening, a timer, a language switch) triggers it, and the array work repeats each time. Computed values are cached until their dependencies change.

**Verify:**

- How many times is it called? A call inside a v-for runs once per row.
- How big is the array? Filtering 9 items is effectively free; filtering 250 orders four times per render is not.

**Fix:** derive the data once.

```js
// before: 4 template calls, each filtering every order on every render
const getOrdersByStatus = (s) => orders.value.filter((o) => o.status === s);

// after: one pass, cached until orders change
const ordersByStatus = computed(() => {
  const groups = {};
  for (const o of orders.value) (groups[o.status] ??= []).push(o);
  return groups;
});
// template: {{ ordersByStatus.Delivered?.length ?? 0 }}
```

**Impact:** for small datasets this is mostly about clarity (Low to Medium). Rate it higher when the data is large or the page re-renders often (sliders, timers, inputs).

### v-if-with-v-for

In Vue 3, `v-if` is evaluated before `v-for`, so `v-if` can't see the loop variable. That is a bug. In Vue 2, `v-for` runs first, so every item is evaluated on every render.

**Fix:** move the filtering into a computed, or wrap the element in `<template v-for>` with the `v-if` inside.

### composable-outside-setup-top-level

A call like `useI18n()` inside `formatDate()` means the composable runs on every call: once per table cell per render.

**Why it matters:**

- Composables that call `inject()`, register lifecycle hooks or create watchers misbehave or warn outside synchronous setup. They can also leak watchers.
- Even "pure" composables do redundant work per call.

**Fix:** call the composable once at the top of setup and close over the result:

```js
const { t, currentLocale } = useI18n(); // once, at the top of setup
const formatDate = (d) =>
  new Date(d).toLocaleDateString(
    currentLocale.value === "ja" ? "ja-JP" : "en-US",
  );
```

**Verify:** read the composable's source to judge severity. Rate it High if it uses `inject` or hooks, and Medium if it only returns module-level refs.

### uncleaned-interval, uncleaned-listener

A `setInterval` or `addEventListener` on `window`/`document` with no matching cleanup keeps running after the component unmounts. Each visit to the route adds another. Suggest cleaning up in `onBeforeUnmount`. **Verify** that the cleanup isn't in another file or a composable.

### deep-watch

`deep: true` traverses the whole object on each trigger. Suggest watching a getter for the specific fields, or replacing the data immutably. This is Low impact unless the object is large or the watcher triggers expensive work.

### large-component

Size alone isn't a problem. A large component matters when it mixes several responsibilities, which makes it hard to change and causes the whole thing to re-render together.

**Find natural seams:**

- **Template regions:** each card, chart, table or modal section with its own data is a child-component candidate. Name the candidate and the line range it covers.
- **Script clusters:** a group of refs plus a load function plus watchers serving one region is a composable candidate, e.g. `useDashboardSummary()`.
- **Style:** a big scoped style block often means the styles belong with the extracted children, or that the rules duplicate global ones.

**Recommend extractions** with names, line ranges, what props/emits each would take, and the expected size after. Don't recommend splitting a component that has one cohesive job just to hit a line count.

### unused-import

Dead code that slightly increases bundle size and reading time. Low impact. Group these into one finding.

### Duplicated CSS (cross-file)

Rules with identical declarations in several components' scoped styles. **Decide the remedy by what else repeats:**

- **The markup repeats too** (the same overlay, header and close button in six modals): extract a shared component, e.g. a `BaseModal` with `title`/`footer` slots, and let the CSS live in that one component.
- **Only the styling repeats** (button styles used in many places): move it to the global stylesheet or a shared CSS file, or use CSS custom properties for repeated values.
- **A scoped rule repeats a global one exactly:** delete the scoped copy.

Report the scale, for example "5 rules / 40 declarations copied across 5 modals". **Check for drift:** a selector redefined in many files with different declarations means the copies have already diverged. Name the variants so the merge preserves intended differences.

### Duplicated template blocks

Identical runs of markup in several files are a shared component (props plus slots) waiting to happen. Repeats within one file are a `v-for` over config or a small local component.

### Duplicated or same-named functions

- **Identical bodies** in several files: move the function to `utils/` (pure helpers) or `composables/` (if it needs reactive state or other composables).
- **Same name, different bodies** (e.g. `formatDate` in 7 files): the copies have drifted. Diff them and list the differences (locale handling, invalid-date guard, format options). Propose one shared helper with options covering the legitimate variants, and point out which differences look like bugs (e.g. a copy that doesn't validate the date).
- **A component re-implements a shared export** (the scanner marks "already exported by"): import the shared one. Check that its behavior matches what the local copy did, such as rounding or currency conversion, and call out any difference.
- **Generic names** like `close()` or `loadData()` usually don't indicate duplication. Look only if the bodies are also similar.

### Eager route components

Every view imported statically in the router ships in the initial bundle. `component: () => import('./views/Reports.vue')` splits each view into its own chunk, loaded on first visit. The usual approach is to keep the landing view eager and lazy-load the rest. Impact grows with view size and number of routes. Check the build output (`npm run build` prints chunk sizes) to quantify it.

### Shared modules list

This is the reuse inventory. When a component hand-rolls something that a listed export already does, that's a reuse finding. A shared module with few importers next to many local copies of the same logic is a strong signal.

---

## 2. Judgment checks (read the code)

The scanner can't see these. Read the target components, or the largest and most central ones when the scope is the whole app.

**Rendering cost**

- **Large lists:** tables rendering hundreds of rows. Look for pagination or virtual scrolling when there are more than a few hundred rows. Suggest `v-memo` on rows whose data rarely changes, and `v-once` for static blocks.
- **Large read-only data in deep reactivity:** big API payloads in `ref`/`reactive` are deeply proxied. `shallowRef` (replace the whole value) or `markRaw` avoids that when items are never mutated in place.
- **Expensive formatting per cell:** `new Date(...).toLocaleDateString(...)` or `Intl.NumberFormat` created per call in large tables. Create the formatter once.
- **Charts and SVG:** path or point calculations in template expressions instead of computed values.
- **`v-if` vs `v-show`:** `v-if` suits heavy, rarely shown content such as modals (no cost until opened). `v-show` suits frequently toggled light content.

**Data flow**

- **Watchers that should be computed:** a watcher that only sets another ref from reactive inputs.
- **Duplicate fetches:** several watchers on overlapping filters each triggering a load, or a load in both `onMounted` and an `immediate` watcher.
- **Input-driven requests:** requests fired on every keystroke or slider step without debounce. Also look for stale responses that can overwrite newer ones (no request token or AbortController).
- **Lost reactivity:** destructuring `reactive()` or props without `toRefs`. This is a correctness issue, but the usual fix is the same kind of refactor.

**Reuse beyond exact copies**

- **The same shape of logic:** `loading`/`error` refs plus a try/catch/finally load plus re-fetch on filter change, repeated across views. That is a composable such as `useAsyncData(fetcher, sources)`.
- **The same modal behavior:** an `isOpen` prop, `close` emit, `Teleport`, `Transition`, escape-key handling. That belongs in a base component.
- **Repeated status-to-class or label maps:** these belong in a shared constants module.
- **Props drilling the same data through several levels:** consider `provide`/`inject` or an existing composable store.

**Bundle**

- **Heavy third-party imports** (`import _ from 'lodash'`, whole icon packs): suggest per-function imports.
- **Large components used only in modals or rarely visited tabs:** suggest `defineAsyncComponent`.

---

## 3. Prioritizing, and what not to recommend

**Impact**

- **High:** a user-visible effect (slowness you can reproduce, broken UI, leaks across navigation), or duplication across 4+ files where drift has already caused differences.
- **Medium:** measurable work wasted on realistic data sizes, or duplication across 2-3 files.
- **Low:** clarity or consistency, with a negligible runtime effect at current data sizes.

**Effort:** S (under an hour, local change), M (one shared component or composable plus its call sites), L (restructuring a large view, or changes touching many files).

**Ordering:** sort by impact, then by lowest effort, so quick wins come first. Put bugs in their own section above the findings table so they can't be missed.

**Don't recommend:**

- `computed`/`v-memo`/virtualization for tiny static data "just in case". Say it's fine instead.
- Rewriting Options API as Composition API, or `setup()` as `<script setup>`, for style alone, especially when the project's conventions specify the current style.
- Merging copies that intentionally differ without naming the differences.
- New dependencies when a few lines of code would do.
- Anything you haven't verified by reading the code at the reported location.
