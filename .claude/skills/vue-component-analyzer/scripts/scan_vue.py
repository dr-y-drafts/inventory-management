#!/usr/bin/env python3
"""
scan_vue.py - structural scanner for Vue single-file components (Python stdlib only).

Collects measurable signals for a performance / code-reuse review:

  per file   size and block sizes, API style, v-for without key or keyed by index,
             v-if on the same element as v-for, v-for over a function call,
             iteration-heavy functions called from the template (re-run every render),
             composables called outside setup's top level, timers/listeners never
             cleaned up, deep watchers, unused imports, components used but not imported
  cross-file duplicated CSS rules, selectors redefined in many files, duplicated or
             same-named functions, duplicated template blocks, eagerly imported route
             components, shared composables/utils and who imports them

It reports SIGNALS, not verdicts. Regex-based parsing has false positives; read the code
at each reported location before recommending anything.

Usage:
  python scan_vue.py [PATH ...] [--json OUT.json] [--top N]

PATH may be directories (searched recursively, skipping node_modules/dist/etc.) or files.
Default: ./src, ./client/src, ./frontend/src or the current directory, first that exists.
Analysing a single component? Still pass the whole src dir as well, so cross-file
duplication and shared-module reuse can be detected; then focus the report on that file.
"""
import argparse
import hashlib
import json
import os
import re
import sys
from collections import defaultdict
from itertools import combinations

SKIP_DIRS = {'node_modules', 'dist', 'build', '.git', '.nuxt', '.output', 'coverage', '.vite'}
SOURCE_EXTS = ('.vue', '.js', '.ts', '.mjs', '.jsx', '.tsx')

# Thresholds (tuned for "worth a look", not hard rules)
LARGE_FILE_LINES = 400
LARGE_TEMPLATE_LINES = 200
LARGE_SCRIPT_LINES = 250
MIN_CSS_DECLS = 3          # ignore tiny CSS rules when looking for duplicates
MIN_FUNC_BODY_CHARS = 80   # ignore trivial functions when looking for duplicates
TEMPLATE_WINDOW = 6        # consecutive template lines that must match to count as a copy
SELECTOR_SPREAD = 3        # a selector defined in >= this many files is reported

BUILTIN_TAGS = {
    'template', 'slot', 'component', 'transition', 'transition-group', 'keep-alive',
    'teleport', 'suspense', 'router-link', 'router-view',
    'Transition', 'TransitionGroup', 'KeepAlive', 'Teleport', 'Suspense',
    'RouterLink', 'RouterView', 'Component', 'Slot',
}
TEMPLATE_GLOBAL_CALLS = {
    't', '$t', '$tc', '$d', '$n', 'String', 'Number', 'Boolean', 'Math', 'JSON', 'Object',
    'Array', 'Date', 'parseInt', 'parseFloat', 'isNaN', 'encodeURIComponent', 'if', 'for',
}
NOT_FUNCTION_NAMES = {
    'if', 'for', 'while', 'switch', 'catch', 'function', 'return', 'with', 'else',
    'setup', 'data', 'computed', 'watch', 'methods', 'props', 'emits', 'components',
    'beforeCreate', 'created', 'beforeMount', 'mounted', 'beforeUpdate', 'updated',
    'beforeUnmount', 'unmounted', 'activated', 'deactivated', 'render', 'constructor',
}
INDEX_LIKE = {'i', 'j', 'k', 'n', 'idx', 'index', 'ind', 'ix', 'key_index', 'rowIndex', 'colIndex'}

ITERATION_RE = re.compile(r'\.(filter|map|reduce|sort|forEach|some|every|find|findIndex|flatMap)\s*\(')
COMPOSABLE_CALL_RE = re.compile(r'(?<![\w$.])(use[A-Z][\w$]*)\s*\(')
TAG_RE = re.compile(
    r'<([A-Za-z][\w.-]*)((?:\s+[^\s"\'>/=]+(?:\s*=\s*(?:"[^"]*"|\'[^\']*\'|[^\s"\'=<>`]+))?)*)\s*/?>',
    re.S)
ATTR_RE = re.compile(r'([^\s"\'>/=]+)(?:\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'=<>`]+)))?', re.S)
CALL_RE = re.compile(r'(?<![\w$.])([A-Za-z_$][\w$]*)\s*\(')
INTERP_RE = re.compile(r'\{\{(.*?)\}\}', re.S)
FUNC_DEF_RES = [
    # const name = async (a, b) => {    /   const name = x => {
    re.compile(r'\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?'
               r'(?:\([^()]*\)|[A-Za-z_$][\w$]*)\s*=>\s*\{'),
    # function name(a) {   /   async function name(a) {
    re.compile(r'\b(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\([^()]*\)\s*\{'),
    # method shorthand inside an object:   name(a) {
    re.compile(r'(?m)^\s*(?:async\s+)?([A-Za-z_$][\w$]*)\s*\([^()]*\)\s*\{'),
]
IMPORT_RE = re.compile(r'^\s*import\s+([^;\'"]+?)\s+from\s+[\'"]([^\'"]+)[\'"]', re.M)


# ---------------------------------------------------------------- helpers

def rel(path, root):
    try:
        return os.path.relpath(path, root)
    except ValueError:
        return path


def line_of(text, pos, base=1):
    """1-based line number of `pos` within `text`, offset by `base` (line where text starts)."""
    return text.count('\n', 0, pos) + base


def mask_code(src, blank_strings=True):
    """Blank comments (and optionally string contents) keeping length and newlines,
    so brace counting and regexes don't trip over code-looking text in strings."""
    out = list(src)
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        nxt = src[i + 1] if i + 1 < n else ''
        if c == '/' and nxt == '/':
            j = src.find('\n', i)
            j = n if j == -1 else j
            for k in range(i, j):
                out[k] = ' '
            i = j
            continue
        if c == '/' and nxt == '*':
            j = src.find('*/', i + 2)
            j = n if j == -1 else j + 2
            for k in range(i, j):
                if src[k] != '\n':
                    out[k] = ' '
            i = j
            continue
        if c in '"\'`':
            q, j = c, i + 1
            while j < n:
                if src[j] == '\\':
                    j += 2
                    continue
                if src[j] == q or (q != '`' and src[j] == '\n'):
                    break
                j += 1
            if blank_strings:
                for k in range(i + 1, min(j, n)):
                    if src[k] != '\n':
                        out[k] = ' '
            i = j + 1
            continue
        i += 1
    return ''.join(out)


def depth_map(masked):
    """depth[i] = brace depth just before character i."""
    depth, d = [0] * (len(masked) + 1), 0
    for i, ch in enumerate(masked):
        depth[i] = d
        if ch == '{':
            d += 1
        elif ch == '}':
            d = max(0, d - 1)
    depth[len(masked)] = d
    return depth


def match_brace(masked, open_pos):
    """Index of the '}' matching the '{' at open_pos, or -1."""
    d = 0
    for i in range(open_pos, len(masked)):
        if masked[i] == '{':
            d += 1
        elif masked[i] == '}':
            d -= 1
            if d == 0:
                return i
    return -1


def kebab_to_pascal(name):
    return ''.join(p[:1].upper() + p[1:] for p in name.split('-'))


def pascal_to_kebab(name):
    return re.sub(r'(?<!^)([A-Z])', r'-\1', name).lower()


def short_hash(s):
    return hashlib.sha1(s.encode('utf-8')).hexdigest()[:12]


# ---------------------------------------------------------------- discovery & parsing

def discover(paths):
    files = []
    for p in paths:
        if os.path.isfile(p):
            if p.endswith(SOURCE_EXTS):
                files.append(os.path.abspath(p))
            continue
        for dirpath, dirnames, filenames in os.walk(p):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith('.')]
            for f in filenames:
                if f.endswith(SOURCE_EXTS) and not f.endswith(('.d.ts', '.spec.js', '.test.js',
                                                               '.spec.ts', '.test.ts')):
                    files.append(os.path.abspath(os.path.join(dirpath, f)))
    return sorted(set(files))


def split_sfc(text):
    """Top-level <template>/<script>/<style> blocks of an SFC.
    Returns list of dicts: kind, attrs, start (1-based line of first content line), content."""
    lines = text.split('\n')
    blocks, i = [], 0
    open_re = re.compile(r'^<(template|script|style)\b([^>]*)>(.*)$')
    while i < len(lines):
        m = open_re.match(lines[i])
        if not m:
            i += 1
            continue
        kind, attrs, rest = m.group(1), m.group(2), m.group(3)
        same_line_close = re.search(r'</%s>\s*$' % kind, rest)
        if same_line_close:
            blocks.append({'kind': kind, 'attrs': attrs, 'start': i + 1,
                           'content': rest[:same_line_close.start()]})
            i += 1
            continue
        j = i + 1
        # The closing tag of a top-level block sits at column 0; nested <template> tags are indented.
        while j < len(lines) and not (lines[j].startswith('</%s>' % kind)):
            j += 1
        content = '\n'.join(([rest] if rest.strip() else []) + lines[i + 1:j])
        start = i + 1 if rest.strip() else i + 2
        blocks.append({'kind': kind, 'attrs': attrs, 'start': start, 'content': content})
        i = j + 1
    return blocks


def extract_functions(script, masked, base_line):
    """Named function definitions: name, line, body (original text), normalized body."""
    funcs, seen = [], set()
    comment_free = mask_code(script, blank_strings=False)
    for rx in FUNC_DEF_RES:
        for m in rx.finditer(masked):
            name = m.group(1)
            if name in NOT_FUNCTION_NAMES:
                continue
            open_pos = m.end() - 1
            if open_pos in seen:
                continue
            close = match_brace(masked, open_pos)
            if close == -1:
                continue
            seen.add(open_pos)
            body = comment_free[open_pos:close + 1]
            funcs.append({
                'name': name,
                'line': line_of(script, m.start(1), base_line),
                'end_line': line_of(script, close, base_line),
                'body': script[open_pos:close + 1],
                'normalized': re.sub(r'\s+', '', body),
                'open_pos': open_pos,
            })
    return funcs


def parse_imports(script):
    imports = []
    for m in IMPORT_RE.finditer(script):
        clause, source = m.group(1).strip(), m.group(2)
        names = []
        braces = re.search(r'\{([^}]*)\}', clause)
        if braces:
            for part in braces.group(1).split(','):
                part = part.strip()
                if not part:
                    continue
                names.append(re.split(r'\s+as\s+', part)[-1].strip())
            clause = clause.replace(braces.group(0), '')
        ns = re.search(r'\*\s+as\s+([\w$]+)', clause)
        if ns:
            names.append(ns.group(1))
            clause = clause.replace(ns.group(0), '')
        default = clause.strip().strip(',').strip()
        if default and re.match(r'^[\w$]+$', default):
            names.append(default)
        imports.append({'names': names, 'source': source,
                        'line': line_of(script, m.start()), 'span': (m.start(), m.end())})
    return imports


# ---------------------------------------------------------------- per-file analysis

def finding(kind, category, file, line, message, **details):
    f = {'kind': kind, 'category': category, 'file': file, 'line': line, 'message': message}
    if details:
        f['details'] = details
    return f


def analyze_template(tpl, tpl_start, path, funcs_by_name):
    out = []
    calls = defaultdict(list)  # function name -> template lines where it is called

    for m in TAG_RE.finditer(tpl):
        tag, attr_text = m.group(1), m.group(2) or ''
        line = line_of(tpl, m.start(), tpl_start)
        attrs = {}
        for a in ATTR_RE.finditer(attr_text):
            val = next((v for v in a.group(2, 3, 4) if v is not None), '')
            attrs[a.group(1)] = val

        if 'v-for' in attrs:
            vfor = attrs['v-for']
            vm = re.match(r'\s*\(?\s*([^)]*?)\s*\)?\s+(?:in|of)\s+(.+)$', vfor, re.S)
            aliases, source = ([], vfor)
            if vm:
                aliases = [a.strip() for a in vm.group(1).split(',') if a.strip()]
                source = vm.group(2).strip()
            key = attrs.get(':key', attrs.get('v-bind:key', attrs.get('key')))
            if key is None and tag != 'template':
                out.append(finding('v-for-missing-key', 'correctness', path, line,
                                   f'<{tag} v-for="{vfor}"> has no :key'))
            elif key is not None and len(aliases) >= 2:
                idx_alias = aliases[-1] if len(aliases) == 3 else aliases[1]
                ident = set(re.findall(r'[A-Za-z_$][\w$]*', key))
                item_alias = re.findall(r'[A-Za-z_$][\w$]*', aliases[0])
                uses_index = idx_alias in ident
                uses_item = any(a in ident for a in item_alias)
                if uses_index and not uses_item and (len(aliases) == 3 or idx_alias in INDEX_LIKE):
                    out.append(finding('v-for-index-key', 'performance', path, line,
                                       f'v-for keyed by index ("{key}") on <{tag}>: '
                                       'reorders/inserts re-render or reuse wrong DOM/state',
                                       v_for=vfor, key=key))
            if 'v-if' in attrs:
                out.append(finding('v-if-with-v-for', 'performance', path, line,
                                   f'<{tag}> has both v-for and v-if; filter in a computed instead',
                                   v_for=vfor, v_if=attrs['v-if']))
            if '(' in source:
                out.append(finding('v-for-over-call', 'performance', path, line,
                                   f'v-for iterates over a call ("{source}"), recomputed on every '
                                   'render; consider a computed', source=source))

        # Bound expressions (not event handlers) are re-evaluated on every render.
        for name, val in attrs.items():
            if not val or name.startswith(('@', 'v-on:')):
                continue
            if name.startswith((':', 'v-bind:')) or name in ('v-if', 'v-else-if', 'v-show',
                                                              'v-html', 'v-text', 'v-for'):
                expr = val
                if name == 'v-for':
                    vm = re.search(r'\s(?:in|of)\s+(.+)$', val, re.S)
                    expr = vm.group(1) if vm else val
                for c in CALL_RE.finditer(expr):
                    calls[c.group(1)].append(line)

    for m in INTERP_RE.finditer(tpl):
        line = line_of(tpl, m.start(), tpl_start)
        for c in CALL_RE.finditer(m.group(1)):
            calls[c.group(1)].append(line)

    for name, lines in sorted(calls.items()):
        if name in TEMPLATE_GLOBAL_CALLS or name not in funcs_by_name:
            continue
        fn = funcs_by_name[name]
        iters = sorted(set(ITERATION_RE.findall(fn['body'])))
        if iters:
            out.append(finding('iteration-in-template-call', 'performance', path, lines[0],
                               f'{name}() runs array work ({", ".join(iters)}) and is called '
                               f'{len(lines)}x from the template, re-running on every render; '
                               'derive it once in a computed',
                               calls=len(lines), call_lines=sorted(set(lines))[:12],
                               defined_at=fn['line']))
    return out


def analyze_script(script, s_start, path, is_setup_sugar, template_text):
    out = []
    masked = mask_code(script)
    depth = depth_map(masked)
    funcs = extract_functions(script, masked, s_start)

    # Composables must run synchronously at setup's top level, not in callbacks/helpers.
    top_depth = None
    if is_setup_sugar:
        top_depth = 0
    else:
        sm = re.search(r'\bsetup\s*\([^)]*\)\s*\{', masked)
        if sm:
            top_depth = depth[sm.end() - 1] + 1
    if top_depth is not None:
        for m in COMPOSABLE_CALL_RE.finditer(masked):
            prefix = masked[max(0, m.start() - 20):m.start()]
            if re.search(r'(function\s+|const\s+|let\s+|var\s+)$', prefix):
                continue  # a definition, not a call
            if depth[m.start()] > top_depth:
                enclosing = None
                for f in funcs:
                    if f['open_pos'] < m.start() and f['body'] and \
                            f['open_pos'] + len(f['body']) > m.start():
                        if enclosing is None or f['open_pos'] > enclosing['open_pos']:
                            enclosing = f
                where = f" inside {enclosing['name']}()" if enclosing else ' inside a nested block'
                out.append(finding('composable-outside-setup-top-level', 'performance', path,
                                   line_of(script, m.start(), s_start),
                                   f'{m.group(1)}() is called{where}; call composables once at '
                                   'the top of setup and reuse the result',
                                   composable=m.group(1),
                                   enclosing=enclosing['name'] if enclosing else None))

    # Resource cleanup
    for opener, closer, kind in (('setInterval', 'clearInterval', 'uncleaned-interval'),
                                 ('addEventListener', 'removeEventListener', 'uncleaned-listener')):
        opens = [m.start() for m in re.finditer(r'\b%s\s*\(' % opener, masked)]
        closes = len(re.findall(r'\b%s\s*\(' % closer, masked))
        if len(opens) > closes:
            out.append(finding(kind, 'performance', path, line_of(script, opens[0], s_start),
                               f'{len(opens)} {opener}() vs {closes} {closer}(); clean up in '
                               'onBeforeUnmount/onUnmounted to avoid leaks',
                               opened=len(opens), cleaned=closes))

    for m in re.finditer(r'\bdeep\s*:\s*true\b', masked):
        out.append(finding('deep-watch', 'performance', path, line_of(script, m.start(), s_start),
                           'deep watcher traverses the whole object on every change; watch a '
                           'specific getter if possible'))

    # Imports: unused, and which components the template can resolve
    imports = parse_imports(script)
    import_free = masked
    for imp in imports:
        a, b = imp['span']
        import_free = import_free[:a] + ' ' * (b - a) + import_free[b:]
    imported_names = set()
    for imp in imports:
        for name in imp['names']:
            imported_names.add(name)
            in_script = re.search(r'(?<![\w$])%s(?![\w$])' % re.escape(name), import_free)
            in_tpl = template_text and (
                re.search(r'(?<![\w$-])%s(?![\w$-])' % re.escape(name), template_text) or
                re.search(r'<%s[\s>/]' % re.escape(pascal_to_kebab(name)), template_text))
            if not in_script and not in_tpl:
                out.append(finding('unused-import', 'maintainability', path,
                                   line_of(script, imp['span'][0], s_start),
                                   f"'{name}' is imported from '{imp['source']}' but never used",
                                   name=name, source=imp['source']))
    return out, funcs, imports, imported_names


def analyze_file(path, root, global_components):
    text = open(path, encoding='utf-8', errors='replace').read()
    rp = rel(path, root)
    info = {'path': rp, 'lines': text.count('\n') + 1, 'findings': []}

    if not path.endswith('.vue'):
        masked = mask_code(text)
        info['functions'] = extract_functions(text, masked, 1)
        info['imports'] = parse_imports(text)
        info['kind'] = 'module'
        return info, text

    info['kind'] = 'sfc'
    blocks = split_sfc(text)
    tpl = next((b for b in blocks if b['kind'] == 'template'), None)
    scripts = [b for b in blocks if b['kind'] == 'script']
    styles = [b for b in blocks if b['kind'] == 'style']
    info['template_lines'] = tpl['content'].count('\n') + 1 if tpl else 0
    info['script_lines'] = sum(s['content'].count('\n') + 1 for s in scripts)
    info['style_lines'] = sum(s['content'].count('\n') + 1 for s in styles)
    info['styles'] = [{'start': s['start'], 'scoped': 'scoped' in s['attrs'], 'content': s['content']}
                      for s in styles]
    info['template'] = tpl

    is_sugar = any(re.search(r'\bsetup\b', s['attrs']) for s in scripts)
    script_text = '\n'.join(s['content'] for s in scripts)
    if is_sugar:
        info['api_style'] = 'script-setup'
    elif re.search(r'\bsetup\s*\(', script_text):
        info['api_style'] = 'setup-function'
    elif re.search(r'\b(data\s*\(|methods\s*:)', script_text):
        info['api_style'] = 'options-api'
    else:
        info['api_style'] = 'none'

    funcs, imported, imports = [], set(), []
    tpl_text = tpl['content'] if tpl else ''
    for s in scripts:
        f_out, f_funcs, f_imports, names = analyze_script(
            s['content'], s['start'], rp, 'setup' in s['attrs'], tpl_text)
        info['findings'] += f_out
        funcs += f_funcs
        imports += f_imports
        imported |= names
    info['functions'] = funcs
    info['imports'] = imports

    if tpl:
        by_name = {}
        for f in funcs:
            by_name.setdefault(f['name'], f)
        info['findings'] += analyze_template(tpl['content'], tpl['start'], rp, by_name)

        # Components used in the template but never imported/registered
        used = set()
        for m in re.finditer(r'<([A-Z][\w]*|[a-z][\w]*-[\w-]+)[\s>/]', tpl['content']):
            used.add(m.group(1))
        for tag in sorted(used):
            pascal = kebab_to_pascal(tag) if '-' in tag else tag
            if tag in BUILTIN_TAGS or pascal in BUILTIN_TAGS:
                continue
            if pascal in imported or tag in imported or pascal in global_components:
                continue
            pos = re.search(r'<%s[\s>/]' % re.escape(tag), tpl['content']).start()
            info['findings'].append(finding(
                'component-not-imported', 'correctness', rp, line_of(tpl['content'], pos, tpl['start']),
                f'<{tag}> is used in the template but not imported or globally registered '
                '(renders nothing and logs "Failed to resolve component")', tag=tag))

    size_reasons = []
    if info['lines'] > LARGE_FILE_LINES:
        size_reasons.append(f"{info['lines']} lines total")
    if info['template_lines'] > LARGE_TEMPLATE_LINES:
        size_reasons.append(f"{info['template_lines']}-line template")
    if info['script_lines'] > LARGE_SCRIPT_LINES:
        size_reasons.append(f"{info['script_lines']}-line script")
    if size_reasons:
        info['findings'].append(finding(
            'large-component', 'maintainability', rp, 1,
            'Large component (' + ', '.join(size_reasons) + '); look for extractable child '
            'components or composables',
            lines=info['lines'], template_lines=info['template_lines'],
            script_lines=info['script_lines'], style_lines=info['style_lines']))
    return info, text


# ---------------------------------------------------------------- cross-file analysis

def css_rules(style):
    css = mask_code(style['content'], blank_strings=False)
    rules = []
    for m in re.finditer(r'([^{}]+)\{([^{}]*)\}', css):
        selector = re.sub(r'\s+', ' ', m.group(1)).strip()
        if not selector or selector.startswith('@'):
            continue
        decls = []
        for d in m.group(2).split(';'):
            if ':' not in d:
                continue
            prop, val = d.split(':', 1)
            val = re.sub(r'\s+', ' ', val.strip())  # kept out of the f-string for Python < 3.12
            decls.append(f"{prop.strip().lower()}:{val}")
        rules.append({'selector': selector, 'decls': tuple(sorted(decls)),
                      'line': line_of(css, m.start(), style['start'])})
    return rules


def duplicate_css(sfcs):
    by_decls = defaultdict(list)
    by_selector = defaultdict(set)
    for f in sfcs:
        for st in f.get('styles', []):
            for r in css_rules(st):
                by_selector[r['selector']].add(f['path'])
                if len(r['decls']) >= MIN_CSS_DECLS:
                    by_decls[r['decls']].append((f['path'], r['selector'], r['line'], st['scoped']))
    groups = []
    for decls, occ in by_decls.items():
        files = sorted({o[0] for o in occ})
        if len(files) < 2:
            continue
        groups.append({'files': files, 'declarations': len(decls),
                       'selectors': sorted({o[1] for o in occ}),
                       'locations': [f'{o[0]}:{o[2]}' + ('' if o[3] else ' (global)') for o in occ]})
    # Roll identical rule groups up by the set of files sharing them, so
    # "5 modals share 22 rules" shows up as one line rather than 22.
    by_fileset = defaultdict(lambda: {'rules': 0, 'declarations': 0, 'selectors': []})
    for g in groups:
        key = tuple(g['files'])
        by_fileset[key]['rules'] += 1
        by_fileset[key]['declarations'] += g['declarations']
        by_fileset[key]['selectors'] += g['selectors']
    rollup = [{'files': list(k), **v} for k, v in by_fileset.items()]
    rollup.sort(key=lambda x: (-x['declarations'] * len(x['files']), x['files']))
    spread = [{'selector': s, 'files': sorted(fs)} for s, fs in by_selector.items()
              if len(fs) >= SELECTOR_SPREAD]
    spread.sort(key=lambda x: (-len(x['files']), x['selector']))
    groups.sort(key=lambda g: (-len(g['files']) * g['declarations'], g['selectors']))
    return {'identical_rule_groups': groups, 'shared_by_file_set': rollup,
            'selectors_in_many_files': spread}


def duplicate_functions(infos, shared):
    shared_exports = {name: path for path, m in shared.items() for name in m['exports']}
    by_body = defaultdict(list)
    by_name = defaultdict(list)
    for f in infos:
        for fn in f.get('functions', []):
            loc = {'file': f['path'], 'line': fn['line'], 'kind': f['kind'],
                   'lines': fn['end_line'] - fn['line'] + 1}
            if len(fn['normalized']) >= MIN_FUNC_BODY_CHARS:
                by_body[short_hash(fn['normalized'])].append({**loc, 'name': fn['name']})
            by_name[fn['name']].append(loc)
    identical = [{'names': sorted({o['name'] for o in occ}), 'locations': occ}
                 for occ in by_body.values() if len(occ) >= 2]
    identical.sort(key=lambda g: (-len(g['locations']), g['names']))
    same_name = []
    for n, occ in by_name.items():
        sfc_files = {o['file'] for o in occ if o['kind'] == 'sfc'}
        # Same helper name in several components, or a component re-implementing a helper
        # that a shared module already exports. Method names on plain modules (e.g. an API
        # client's deleteTask) colliding with a component wrapper are not interesting.
        shadows = shared_exports.get(n)
        if len(sfc_files) >= 2 or (shadows and sfc_files):
            same_name.append({'name': n, 'locations': occ, 'shared_export_in': shadows})
    same_name.sort(key=lambda g: (-len(g['locations']), g['name']))
    return {'identical_bodies': identical, 'same_name_in_multiple_files': same_name}


def duplicate_template_blocks(sfcs):
    windows = defaultdict(list)
    norm_by_file = {}
    for f in sfcs:
        tpl = f.get('template')
        if not tpl:
            continue
        rows = []
        for off, raw in enumerate(tpl['content'].split('\n')):
            s = re.sub(r'\s+', ' ', raw.strip())
            if s:
                rows.append((s, tpl['start'] + off))
        norm_by_file[f['path']] = rows
        for i in range(len(rows) - TEMPLATE_WINDOW + 1):
            win = [r[0] for r in rows[i:i + TEMPLATE_WINDOW]]
            # Skip windows of closing tags / boilerplate: need a few substantive lines.
            if sum(1 for w in win if len(w) >= 12 and not w.startswith('</')) < 3:
                continue
            windows[short_hash('\n'.join(win))].append((f['path'], i))
    pairs = defaultdict(set)
    for occ in windows.values():
        if len(occ) < 2 or len(occ) > 40:
            continue
        for (fa, ia), (fb, ib) in combinations(sorted(occ), 2):
            if fa == fb and abs(ia - ib) < TEMPLATE_WINDOW:
                continue
            pairs[(fa, fb)].add((ia, ib))
    # Merge consecutive matching windows into runs per file pair, then cluster runs with
    # identical content so "same header markup in 6 modals" is one entry, not 15 pairs.
    clusters = {}
    for (fa, fb), starts in pairs.items():
        starts = sorted(starts)
        run_start = prev = None
        for ia, ib in starts + [(None, None)]:
            if prev is not None and ia is not None and (ia, ib) == (prev[0] + 1, prev[1] + 1):
                prev = (ia, ib)
                continue
            if run_start is not None:
                ra, rb = norm_by_file[fa], norm_by_file[fb]
                a_end, b_end = prev[0] + TEMPLATE_WINDOW - 1, prev[1] + TEMPLATE_WINDOW - 1
                content = '\n'.join(r[0] for r in ra[run_start[0]:a_end + 1])
                c = clusters.setdefault(short_hash(content), {
                    'matching_lines': a_end - run_start[0] + 1,
                    'preview': ra[run_start[0]][0][:80], 'locations': set()})
                c['locations'].add(f'{fa}:{ra[run_start[0]][1]}-{ra[a_end][1]}')
                c['locations'].add(f'{fb}:{rb[run_start[1]][1]}-{rb[b_end][1]}')
            run_start = prev = (ia, ib) if ia is not None else None
    blocks = [{**c, 'locations': sorted(c['locations'])} for c in clusters.values()]
    blocks.sort(key=lambda b: (-b['matching_lines'] * len(b['locations']), b['preview']))
    return blocks


def router_eager_imports(infos, texts):
    out = []
    for f in infos:
        if f['kind'] != 'module':
            continue
        text = texts[f['path']]
        if 'createRouter' not in text and 'routes' not in text:
            continue
        for imp in f.get('imports', []):
            if not imp['source'].endswith('.vue'):
                continue
            for name in imp['names']:
                if re.search(r'component\s*:\s*%s\b' % re.escape(name), text):
                    out.append({'file': f['path'], 'line': imp['line'], 'component': name,
                                'source': imp['source']})
    lazy = sum(len(re.findall(r'component\s*:\s*\(\s*\)\s*=>\s*import\(', texts[p])) for p in texts)
    return {'eager_route_components': out, 'lazy_route_components': lazy}


def shared_modules(infos):
    shared = {}
    for f in infos:
        if f['kind'] != 'module':
            continue
        if not re.search(r'(^|/)(composables|utils|helpers|lib|hooks|services)/', f['path']):
            continue
        text = open(f['abs'], encoding='utf-8', errors='replace').read()
        exports = re.findall(r'export\s+(?:async\s+)?function\s+([\w$]+)', text)
        exports += re.findall(r'export\s+(?:const|let|var|class)\s+([\w$]+)', text)
        for grp in re.findall(r'export\s*\{([^}]*)\}', text):
            exports += [re.split(r'\s+as\s+', x.strip())[-1] for x in grp.split(',') if x.strip()]
        if re.search(r'export\s+default\b', text):
            exports.append('default')
        stem = os.path.splitext(os.path.basename(f['path']))[0]
        importers = []
        for g in infos:
            for imp in g.get('imports', []) or []:
                src_stem = os.path.splitext(os.path.basename(imp['source']))[0]
                if src_stem == stem and not imp['source'].startswith(('vue', '@vue')):
                    importers.append(g['path'])
        shared[f['path']] = {'exports': sorted(set(exports)), 'imported_by': sorted(set(importers))}
    return shared


# ---------------------------------------------------------------- main

def default_paths():
    for p in ('src', 'client/src', 'frontend/src', 'app/src'):
        if os.path.isdir(p):
            return [p]
    return ['.']


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('paths', nargs='*')
    ap.add_argument('--json', dest='json_out', help='write full results to this JSON file')
    ap.add_argument('--top', type=int, default=8, help='entries shown per section (default 8)')
    args = ap.parse_args()

    paths = args.paths or default_paths()
    root = os.path.commonpath([os.path.abspath(p) for p in paths])
    if os.path.isfile(root):
        root = os.path.dirname(root)
    files = discover(paths)
    if not files:
        print('No .vue/.js/.ts files found under: ' + ', '.join(paths), file=sys.stderr)
        sys.exit(1)

    # Globally registered components: app.component('Name', ...)
    global_components = set()
    for p in files:
        if not p.endswith('.vue'):
            t = open(p, encoding='utf-8', errors='replace').read()
            global_components |= set(re.findall(r'\.component\(\s*[\'"]([\w-]+)[\'"]', t))
    global_components |= {kebab_to_pascal(c) for c in list(global_components)}

    infos, texts = [], {}
    for p in files:
        info, text = analyze_file(p, root, global_components)
        info['abs'] = p
        infos.append(info)
        texts[info['path']] = text

    sfcs = [i for i in infos if i['kind'] == 'sfc']
    shared = shared_modules(infos)
    cross = {
        'css': duplicate_css(sfcs),
        'functions': duplicate_functions(infos, shared),
        'template_blocks': duplicate_template_blocks(sfcs),
        'routes': router_eager_imports(infos, texts),
    }
    findings = [f for i in infos for f in i['findings']]

    result = {
        'root': root,
        'files_scanned': len(files),
        'components': [{k: i.get(k) for k in ('path', 'lines', 'template_lines', 'script_lines',
                                               'style_lines', 'api_style')} for i in sfcs],
        'findings': findings,
        'cross_file': cross,
        'shared_modules': shared,
    }
    if args.json_out:
        with open(args.json_out, 'w') as fh:
            json.dump(result, fh, indent=2)

    print_summary(result, args.top, args.json_out)


def print_summary(r, top, json_out):
    p = print
    p(f"# Vue structure scan: {r['root']}")
    p(f"{r['files_scanned']} files, {len(r['components'])} components"
      + (f" (full details: {json_out})" if json_out else ''))
    p('\n## Components by size (lines: total / template / script / style, API style)')
    for c in sorted(r['components'], key=lambda c: -c['lines'])[:max(top, 12)]:
        p(f"  {c['lines']:5} / {c['template_lines']:4} / {c['script_lines']:4} / {c['style_lines']:4}  "
          f"{c['path']}  [{c['api_style']}]")

    by_kind = defaultdict(list)
    for f in r['findings']:
        by_kind[f['kind']].append(f)
    order = ['component-not-imported', 'v-for-missing-key', 'composable-outside-setup-top-level',
             'iteration-in-template-call', 'v-for-over-call', 'v-if-with-v-for', 'v-for-index-key',
             'uncleaned-interval', 'uncleaned-listener', 'deep-watch', 'large-component',
             'unused-import']
    p('\n## Per-file signals')
    if not by_kind:
        p('  none')
    for kind in order + sorted(k for k in by_kind if k not in order):
        items = by_kind.get(kind)
        if not items:
            continue
        p(f"\n### {kind} ({len(items)})")
        for f in items[:top]:
            p(f"  {f['file']}:{f['line']}  {f['message']}")
        if len(items) > top:
            p(f'  ... {len(items) - top} more')

    css = r['cross_file']['css']
    p(f"\n## Duplicated CSS ({len(css['identical_rule_groups'])} identical rules across files)")
    for g in css['shared_by_file_set'][:top]:
        sel = ', '.join(sorted(set(g['selectors']))[:6])
        more = '' if len(set(g['selectors'])) <= 6 else ', ...'
        p(f"  {g['rules']} rules / {g['declarations']} declarations shared by "
          f"{len(g['files'])} files: {', '.join(g['files'])}\n      selectors: {sel}{more}")
    if css['selectors_in_many_files']:
        p(f"\n  Selectors defined in {SELECTOR_SPREAD}+ files (copies may have drifted):")
        for s in css['selectors_in_many_files'][:top]:
            p(f"    {s['selector']}  x{len(s['files'])}: {', '.join(s['files'])}")

    fn = r['cross_file']['functions']
    p(f"\n## Duplicated functions")
    for g in fn['identical_bodies'][:top]:
        locs = ', '.join(f"{l['file']}:{l['line']}" for l in g['locations'])
        p(f"  identical body ({g['locations'][0]['lines']} lines) {'/'.join(g['names'])}: {locs}")
    for g in fn['same_name_in_multiple_files'][:top]:
        locs = ', '.join(f"{l['file']}:{l['line']}" for l in g['locations'])
        note = f"  <- already exported by {g['shared_export_in']}" if g['shared_export_in'] else ''
        p(f"  same name {g['name']}() in {len({l['file'] for l in g['locations']})} files: {locs}{note}")
    if not fn['identical_bodies'] and not fn['same_name_in_multiple_files']:
        p('  none')

    tb = r['cross_file']['template_blocks']
    p(f"\n## Duplicated template blocks ({len(tb)}, >= {TEMPLATE_WINDOW} matching lines)")
    for b in tb[:top]:
        p(f"  {b['matching_lines']} lines in {len(b['locations'])} places, starting \"{b['preview']}\"\n"
          f"      {', '.join(b['locations'])}")

    rt = r['cross_file']['routes']
    if rt['eager_route_components']:
        names = ', '.join(x['component'] for x in rt['eager_route_components'])
        p(f"\n## Routes: {len(rt['eager_route_components'])} eagerly imported route components "
          f"({rt['lazy_route_components']} lazy) in {rt['eager_route_components'][0]['file']}: {names}")

    p('\n## Shared modules (reuse targets) and importers')
    if not r['shared_modules']:
        p('  none found under composables/, utils/, helpers/, lib/, hooks/, services/')
    for path, m in sorted(r['shared_modules'].items()):
        p(f"  {path}: exports {', '.join(m['exports']) or '-'}; imported by "
          f"{len(m['imported_by'])} file(s)")


if __name__ == '__main__':
    main()
