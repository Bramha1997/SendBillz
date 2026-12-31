import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
import html
import json
from pathlib import Path
import re
import sys
import threading
import webbrowser
import subprocess

import tree_sitter
import tree_sitter_c_sharp

SKIP_DIRS = {'bin', 'obj', '.git', '.vs', 'packages', 'TestResults', 'Migrations'}
GENERATED_SUFFIXES = ('.g.cs', '.g.i.cs', '.designer.cs', '.assemblyinfo.cs', 'modelsnapshot.cs')

SEVERITY_ORDER = {'INFO': 1, 'WARNING': 2, 'ERROR': 3, 'CRITICAL': 4}
SARIF_LEVEL_MAP = {
    'CRITICAL': 'error',
    'ERROR': 'error',
    'WARNING': 'warning',
    'INFO': 'note',
}

RULES = {
    'DN001': ('WARNING', 'Encoding'),
    'DN002': ('WARNING', 'Maintainability'),
    'DN003': ('INFO', 'Architecture'),
    'DN004': ('WARNING', 'Security'),
    'DN005': ('WARNING', 'Memory Leak'),
    'DN006': ('CRITICAL', 'Dependency Injection'),
    'DN007': ('CRITICAL', 'Memory Leak'),
    'DN008': ('WARNING', 'Memory Leak'),
    'DN009': ('CRITICAL', 'Memory Leak'),
    'DN010': ('INFO', 'WPF / Performance'),
    'DN011': ('CRITICAL', 'Security'),
    'DN012': ('WARNING', 'WPF / UI Threading'),
    'DN013': ('CRITICAL', 'Deadlock'),
    'DN014': ('WARNING', 'Async / Reliability'),
    'DN015': ('CRITICAL', 'Async / Reliability'),
    'DN016': ('INFO', 'Code Quality'),
    'DN017': ('ERROR', 'Complexity'),
    'DN018': ('WARNING', 'Complexity'),
    'DN019': ('WARNING', 'Code Quality'),
    'DN020': ('ERROR', 'Async / Reliability'),
    'DN021': ('INFO', 'Naming Convention'),
    'DN022': ('WARNING', 'CancellationToken'),
    'DN023': ('INFO', 'Documentation'),
    'DN024': ('INFO', 'Async / Reliability'),
    'DN025': ('WARNING', 'WPF / UI Threading'),
    'DN026': ('CRITICAL', 'Deadlock'),
    'DN027': ('INFO', 'Code Quality'),
    'DN028': ('ERROR', 'Async / Reliability'),
    'DN029': ('WARNING', 'Dependency Injection'),
    'DN030': ('CRITICAL', 'Async / Reliability'),
    'DN031': ('WARNING', 'EF Core / LINQ'),
    'DN032': ('INFO', 'EF Core / LINQ'),
    'DN033': ('INFO', 'EF Core / LINQ'),
    'DN034': ('INFO', 'EF Core / LINQ'),
    'DN035': ('INFO', 'EF Core / LINQ'),
    'DN036': ('WARNING', 'Logging / Performance'),
    'DN037': ('CRITICAL', 'Security'),
    'DN038': ('CRITICAL', 'Security'),
    'DN039': ('ERROR', 'Security'),
    'DN040': ('WARNING', 'Security'),
    'DN041': ('WARNING', 'Architecture'),
    'DN042': ('INFO', 'EF Core / LINQ'),
    'DN043': ('CRITICAL', 'Memory Leak'),
    'DN044': ('CRITICAL', 'Memory Leak'),
    'DN045': ('ERROR', 'Correctness'),
    'DN046': ('ERROR', 'Security'),
    'DN047': ('CRITICAL', 'Security'),
    'DN048': ('WARNING', 'Race Condition'),
    'DN049': ('ERROR', 'Correctness'),
    'DN050': ('ERROR', 'Deadlock'),
    'DN051': ('ERROR', 'Code Quality'),
    'DN052': ('ERROR', 'Code Quality'),
    'DN053': ('WARNING', 'Security'),
    'DN054': ('CRITICAL', 'Security'),
    'DN055': ('CRITICAL', 'Security'),
    'DN056': ('WARNING', 'EF Core / LINQ'),
    'DN057': ('WARNING', 'Performance'),
    'DN058': ('WARNING', 'Architecture'),
    'DN059': ('CRITICAL', 'Security'),
    'DN060': ('ERROR', 'Async / Reliability'),
    'DN061': ('WARNING', 'EF Core / LINQ'),
    'DN062': ('ERROR', 'Security'),
    'DN063': ('WARNING', 'Dispose Pattern'),
    'DN064': ('ERROR', 'Memory Leak'),
    'DN065': ('WARNING', 'Dispose Pattern'),
    'DN066': ('CRITICAL', 'WPF / Memory Leak'),
    'DN067': ('WARNING', 'Performance / Security'),
    'DN068': ('ERROR', 'Dependency Injection'),
}

_CS_LANGUAGE = tree_sitter.Language(tree_sitter_c_sharp.language())
_THREAD_LOCAL = threading.local()

def get_parser() -> tree_sitter.Parser:
    parser = getattr(_THREAD_LOCAL, 'parser', None)
    if parser is None:
        parser = tree_sitter.Parser(_CS_LANGUAGE)
        _THREAD_LOCAL.parser = parser
    return parser
    
def get_changed_cs_files(repo_dir: Path, base_ref: str) -> set[Path]:
    """Returns a set of resolved Paths for .cs files changed relative to base_ref (including untracked files for HEAD)."""
    try:
        # Get git repository root so relative git paths resolve accurately
        git_root = Path(
            subprocess.check_output(['git', 'rev-parse', '--show-toplevel'], cwd=repo_dir, text=True).strip()
        )

        # 1. Tracked modified/added/renamed files (--diff-filter=ACMRT excludes deleted files)
        cmd = ['git', 'diff', '--name-only', '--diff-filter=ACMRT', base_ref]
        output = subprocess.check_output(cmd, cwd=repo_dir, text=True, stderr=subprocess.DEVNULL)
        changed_lines = output.splitlines()

        # 2. Include untracked new files (respecting .gitignore) when inspecting local working tree changes
        if base_ref.upper() == 'HEAD':
            untracked_cmd = ['git', 'ls-files', '--others', '--exclude-standard']
            untracked_out = subprocess.check_output(untracked_cmd, cwd=repo_dir, text=True, stderr=subprocess.DEVNULL)
            changed_lines.extend(untracked_out.splitlines())

        return {
            (git_root / line.strip()).resolve()
            for line in changed_lines
            if line.strip().lower().endswith('.cs')
        }
    except subprocess.CalledProcessError as exc:
        print(f"[WARNING] Git diff failed for ref '{base_ref}': {exc}. Falling back to full scan.", flush=True)
        return set()

# --- END OF CHUNK 1 ---
DISPOSABLE_TYPES = {
    'HttpClient', 'SqlConnection', 'SqlCommand', 'SqlDataReader',
    'FileStream', 'StreamReader', 'StreamWriter', 'MemoryStream',
    'BinaryReader', 'BinaryWriter', 'Timer', 'DispatcherTimer',
    'CancellationTokenSource', 'SemaphoreSlim', 'Mutex',
    'ManualResetEventSlim', 'WebClient', 'DbContext',
}

ASYNC_DISPOSABLE_TYPES = {
    'DbContext', 'SqlConnection', 'SqlDataReader', 'FileStream',
    'StreamWriter', 'BinaryWriter', 'Utf8JsonWriter', 'Timer',
    'CancellationTokenSource', 'IAsyncEnumerator',
}

CLEANUP_METHOD_NAMES = {
    'Dispose', 'DisposeAsync', 'Cleanup', 'CleanUp',
    'Unloaded', 'OnUnloaded', 'Closing', 'OnClosing', 'Closed', 'OnClosed',
    'Unsubscribe', 'RemoveHandlers', 'DetachEvents', 'Teardown',
    # Add .NET MAUI lifecycle methods:
    'OnDisappearing', 'OnNavigatedFrom', 'OnHandlerChanging', 'DisconnectHandler'
}

MAUI_UI_IDENTIFIERS = {
    "DisplayAlert", "DisplayAlertAsync", "DisplayActionSheet", "DisplayPromptAsync",
    "MainThread", "Shell", "Application.Current", "Window", "Page",
    "FilePicker", "MediaPicker", "Share", "Launcher", "Permissions"
}

CALLABLE_SCOPE_NODES = {
    'method_declaration',
    'constructor_declaration',
    'destructor_declaration',
    'local_function_statement',
    'lambda_expression',
    'anonymous_method_expression',
}

TIMER_TYPES = {'Timer', 'DispatcherTimer'}

FREEZABLE_TYPES = {
    'SolidColorBrush', 'LinearGradientBrush', 'RadialGradientBrush',
    'Pen', 'PathGeometry', 'StreamGeometry', 'CombinedGeometry',
}

EF_DB_CALLS = {
    'SaveChanges', 'SaveChangesAsync',
    'ToList', 'ToListAsync', 'ToArray', 'ToArrayAsync',
    'First', 'FirstAsync', 'FirstOrDefault', 'FirstOrDefaultAsync',
    'Single', 'SingleAsync', 'SingleOrDefault', 'SingleOrDefaultAsync',
    'Any', 'AnyAsync', 'Count', 'CountAsync', 'Find', 'FindAsync',
    'ExecuteSqlRaw', 'ExecuteSqlRawAsync',
    'ExecuteUpdate', 'ExecuteUpdateAsync',
    'ExecuteDelete', 'ExecuteDeleteAsync',
}

SYNC_FILE_METHODS = {
    'ReadAllText', 'WriteAllText', 'ReadAllLines', 'WriteAllLines',
    'ReadAllBytes', 'WriteAllBytes', 'AppendAllText',
}

MATERIALIZATION_METHODS = {'ToList', 'ToArray', 'AsEnumerable'}
LINQ_FILTER_OR_EXEC_METHODS = {
    'Where', 'Take', 'Skip', 'OrderBy', 'OrderByDescending',
    'First', 'FirstOrDefault', 'Single', 'SingleOrDefault', 'Any', 'Count',
}
WHERE_COMBINABLE_METHODS = {
    'First', 'FirstOrDefault', 'Single', 'SingleOrDefault',
    'Any', 'Count', 'Last', 'LastOrDefault',
}

COMPLEXITY_NODE_TYPES = {
    'if_statement', 'for_statement', 'foreach_statement',
    'while_statement', 'do_statement', 'switch_section',
    'switch_expression_arm', 'catch_clause', 'conditional_expression',
}

TYPE_DECL_NODES = {'class_declaration', 'record_declaration', 'struct_declaration'}
LOOP_NODE_TYPES = {'for_statement', 'foreach_statement', 'while_statement', 'do_statement'}

NUMERIC_VAR_NAMES = {
    'count', 'total', 'sum', 'index', 'idx', 'i', 'j', 'k',
    'offset', 'size', 'length', 'len', 'step', 'amount', 'value', 'val',
}

ASYNC_SUFFIX_EXEMPT_NAMES = {'Main'}
SENSITIVE_KEYWORDS_RE = re.compile(
    r'(?:password|passwd|pwd|secret|token|apikey|api_key|authorization|connectionstring|ssn|creditcard)',
    re.IGNORECASE,
)
MONEY_VAR_RE = re.compile(
    r'(?:price|amount|balance|total|tax|salary|cost|fee|revenue|discount)',
    re.IGNORECASE,
)
SENSITIVE_RANDOM_RE = re.compile(r'(?:token|secret|password|key|otp|nonce|salt)', re.IGNORECASE)
HTTP_UNSAFE_RE = re.compile(r'^"http://(?!(?:localhost|127\.0\.0\.1)\b)', re.IGNORECASE)
SUPPRESSION_RE = re.compile(r'//\s*analyzer-disable(?:\s+(?P<tokens>[^\n]+))?$', re.IGNORECASE)
SUPPRESSION_START_RE = re.compile(r'//\s*analyzer-disable-start(?:\s+(?P<tokens>[^\n]+))?$', re.IGNORECASE)
SUPPRESSION_END_RE = re.compile(r'//\s*analyzer-disable-end\b', re.IGNORECASE)
CONN_STR_LITERAL_RE = re.compile(
    r'(?:Server|Data Source|Host)\s*=[^;"\']+;.*?(?:Password|Pwd|User ID|Uid|AccountKey|SharedAccessKey)\s*=',
    re.IGNORECASE,
)

MONETARY_NAME_RE = re.compile(
    r"\b(unitPrice|salePrice|netPrice|grossPrice|price|subTotal|grandTotal|totalAmount|amount|balance|tax|gst|cgst|sgst|igst|salary|cost|fee|revenue|discountAmount|discount)\b",
    re.IGNORECASE
)
NON_MONETARY_SUFFIX_RE = re.compile(
    r"(Count|Pages|Items|Width|Height|Index|Rows|Columns|Length|Size|Limit|Max|Min|Percent|Percentage|Rate)$",
    re.IGNORECASE
)

SECRET_VAR_RE = re.compile(
    r'(password|passwd|pwd|secret|apiKey|authToken|accessToken|privateKey|connectionString)',
    re.IGNORECASE,
)
SAFE_KEY_NAME_RE = re.compile(
    r'(KeyName|StorageKey|PrefKey|PreferenceKey|SettingKey|Header|Error|Message|Msg|Label|Title|Placeholder|Hint|Prompt)$',
    re.IGNORECASE,
)

@dataclass
class TypeScope:
    name: str
    line: int
    base_types: set = field(default_factory=set)
    subscribed_events: dict = field(default_factory=dict)
    unsubscribed_targets: set = field(default_factory=set)
    cleanup_unsubscribed_targets: set = field(default_factory=set)
    disposable_fields: list = field(default_factory=list)
    dbcontext_fields: set = field(default_factory=set)
    holds_dbcontext: bool = False
    timer_lines: list = field(default_factory=list)
    has_stop_or_dispose: bool = False
    messenger_reg_line: int | None = None
    has_messenger_unreg: bool = False
    has_freeze_call: bool = False
    freezable_lines: list = field(default_factory=list)
    has_xml_resolver_null: bool = False
    xml_doc_lines: list = field(default_factory=list)
    has_dispose_method: bool = False
    has_gc_suppress_finalize: bool = False
    disposed_fields: set = field(default_factory=set)
    async_disposable_fields: list = field(default_factory=list)
    binding_set_line: int | None = None
    has_binding_clear: bool = False
    has_finalizer_or_virtual_dispose: bool = False

@dataclass
class CallableScope:
    kind: str  # 'method', 'constructor', 'local_function', 'lambda'
    leaf_name: str
    is_cleanup_method: bool = False
    has_try: bool = False
    has_await: bool = False
    symbol_table: dict = field(default_factory=dict)  # var_name -> inferred simple type

@dataclass
class MethodScope:
    name: str
    leaf_name: str
    line: int
    is_async: bool
    is_override: bool
    access: str
    ret_text: str
    params_text: str
    looks_like_event_handler: bool
    body_lines: int
    has_try: bool = False
    has_await: bool = False
    complexity: int = 1
    save_changes_lines: list = field(default_factory=list)
    has_maui_ui_call: bool = False

# --- END OF CHUNK 2 ---

def infer_inferred_type(decl_type_name: str, init_node: tree_sitter.Node | None, source_bytes: bytes) -> str:
    if decl_type_name and decl_type_name != 'var':
        return decl_type_name
    if init_node is None:
        return ''
    if init_node.type == 'object_creation_expression':
        return get_simple_type_name(init_node.child_by_field_name('type'), source_bytes)
    if init_node.type == 'implicit_object_creation_expression':
        return decl_type_name if decl_type_name != 'var' else ''
    if init_node.type == 'invocation_expression':
        full_callee, leaf = get_invoked_member_chain(init_node, source_bytes)
        if leaf in {'CreateDbContext', 'CreateDbContextAsync'}:
            return 'DbContext'
        if leaf == 'CreateClient' and 'HttpClientFactory' in full_callee:
            return 'HttpClient'
    return ''

def lookup_symbol_type(name: str, callable_stack: list[CallableScope], cur_type: TypeScope | None) -> str:
    clean = name.removeprefix('this.').strip()
    for cs in reversed(callable_stack):
        if clean in cs.symbol_table:
            return cs.symbol_table[clean]
    if cur_type is not None:
        if clean in cur_type.dbcontext_fields:
            return 'DbContext'
        for fname, ftype in cur_type.disposable_fields:
            if fname == clean:
                return ftype
    return ''

def is_dbcontext_receiver(full_callee: str, callable_stack: list[CallableScope], cur_type: TypeScope | None) -> bool:
    if re.search(r'\b_?(?:db|context|dbContext)\.[A-Za-z_]\w*\b', full_callee):
        return True
    root_ident = full_callee.split('.')[0].removeprefix('this.')
    sym_type = lookup_symbol_type(root_ident, callable_stack, cur_type)
    return sym_type.endswith('DbContext')

def resolve_cs_files(solution_or_dir, git_diff_ref: str | None = None):
    target = Path(solution_or_dir)
    if not target.exists():
        return None, [], False, False, False

    search_roots = []
    csproj_files = []
    if target.is_file() and target.suffix.lower() == '.sln':
        sln_text = target.read_text(encoding='utf-8', errors='ignore')
        proj_paths = re.findall(
            r'Project\([^)]+\)\s*=\s*"[^"]+",\s*"([^"]+\.csproj)"',
            sln_text,
            re.IGNORECASE,
        )
        for rel in proj_paths:
            csproj_path = (target.parent / rel.replace('\\', '/')).resolve()
            if csproj_path.exists():
                csproj_files.append(csproj_path)
                search_roots.append(csproj_path.parent)
        if not search_roots:
            search_roots.append(target.parent.resolve())
        root_path = target.parent.resolve()
    else:
        root_path = target.resolve()
        search_roots.append(root_path)
        csproj_files.extend(root_path.rglob('*.csproj'))

    is_wpf_solution = False
    is_maui_solution = False
    requires_xml_docs = False
    for cp in csproj_files:
        try:
            cp_text = cp.read_text(encoding='utf-8', errors='ignore')
            if re.search(r'<UseWPF>\s*true\s*</UseWPF>', cp_text, re.IGNORECASE):
                is_wpf_solution = True
            if re.search(r'<UseMaui>\s*true\s*</UseMaui>', cp_text, re.IGNORECASE):
                is_maui_solution = True
            if re.search(r'<GenerateDocumentationFile>\s*true\s*</GenerateDocumentationFile>', cp_text, re.IGNORECASE):
                requires_xml_docs = True
        except OSError:
            pass

    seen = set()
    cs_files = []
    for root in search_roots:
        for f in root.rglob('*.cs'):
            if any(part in SKIP_DIRS for part in f.parts):
                continue
            if f.name.lower().endswith(GENERATED_SUFFIXES):
                continue
            resolved = f.resolve()
            if resolved not in seen:
                seen.add(resolved)
                cs_files.append(resolved)

    if git_diff_ref:
        changed_files = get_changed_cs_files(root_path, git_diff_ref)
        cs_files = [f for f in cs_files if f in changed_files]

    return root_path, sorted(cs_files), is_wpf_solution, is_maui_solution, requires_xml_docs

def node_text(node: tree_sitter.Node, source_bytes: bytes) -> str:
    return source_bytes[node.start_byte:node.end_byte].decode('utf-8', errors='replace')

def node_line(node: tree_sitter.Node) -> int:
    return node.start_point[0] + 1

def find_ancestor(node: tree_sitter.Node, target_types: set) -> tree_sitter.Node | None:
    curr = node.parent
    while curr is not None:
        if curr.type in target_types:
            return curr
        curr = curr.parent
    return None

def contains_node_type(root: tree_sitter.Node, target_types: set) -> bool:
    stack = [root]
    while stack:
        curr = stack.pop()
        if curr.type in target_types:
            return True
        stack.extend(curr.children)
    return False

def get_simple_type_name(type_node: tree_sitter.Node | None, source_bytes: bytes) -> str:
    if type_node is None:
        return ''
    if type_node.type == 'nullable_type':
        for child in type_node.named_children:
            return get_simple_type_name(child, source_bytes)
    if type_node.type == 'qualified_name':
        return get_simple_type_name(type_node.child_by_field_name('name'), source_bytes)
    if type_node.type == 'generic_name':
        for child in type_node.named_children:
            if child.type == 'identifier':
                return node_text(child, source_bytes)
    return node_text(type_node, source_bytes).strip()

def get_invoked_member_chain(inv_node: tree_sitter.Node, source_bytes: bytes) -> tuple[str, str]:
    func_node = inv_node.child_by_field_name('function')
    if func_node is None:
        return '', ''
    full_text = node_text(func_node, source_bytes).strip()
    if func_node.type == 'member_access_expression':
        leaf = get_simple_type_name(func_node.child_by_field_name('name'), source_bytes)
        return full_text, leaf
    if func_node.type == 'generic_name':
        return full_text, get_simple_type_name(func_node, source_bytes)
    if func_node.type == 'identifier':
        return full_text, full_text
    return full_text, full_text.split('.')[-1]

def get_modifiers(decl_node: tree_sitter.Node, source_bytes: bytes) -> set[str]:
    return {
        node_text(child, source_bytes).strip()
        for child in decl_node.children
        if child.type == 'modifier'
    }

def has_xml_doc(lines: list[str], decl_line_1based: int) -> bool:
    idx = decl_line_1based - 2
    while idx >= 0:
        stripped = lines[idx].strip()
        if stripped == '' or stripped.startswith('['):
            idx -= 1
            continue
        return stripped.startswith('///')
    return False
# --- END OF CHUNK 3 ---

def build_suppression_map(lines: list[str]):
    file_disabled = False
    suppressions = {}
    active_block_tokens = set()

    for idx, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()
        if re.match(r'^//\s*analyzer-disable-file\b', stripped, re.IGNORECASE):
            file_disabled = True
            continue

        if SUPPRESSION_END_RE.search(raw_line):
            active_block_tokens.clear()
            continue

        start_m = SUPPRESSION_START_RE.search(raw_line)
        if start_m:
            raw_toks = start_m.group('tokens')
            toks = {t.strip().lower() for t in raw_toks.split(',') if t.strip()} if raw_toks else {'*'}
            active_block_tokens.update(toks)
            continue

        if active_block_tokens:
            suppressions.setdefault(idx, set()).update(active_block_tokens)

        m = SUPPRESSION_RE.search(raw_line)
        if not m:
            continue

        raw_toks = m.group('tokens')
        toks = {t.strip().lower() for t in raw_toks.split(',') if t.strip()} if raw_toks else {'*'}
        target_line = idx + 1 if stripped.startswith('//') else idx
        suppressions.setdefault(target_line, set()).update(toks)

    return file_disabled, suppressions

def is_async_call_unawaited(inv_node: tree_sitter.Node, source_bytes: bytes) -> bool:
    curr = inv_node
    parent = curr.parent
    while parent is not None:
        ptype = parent.type
        if ptype in {'await_expression', 'return_statement', 'arrow_expression_clause', 'variable_declarator', 'argument'}:
            return False
        if ptype == 'assignment_expression' and parent.child_by_field_name('right') == curr:
            return False
        if ptype == 'member_access_expression':
            chained_name = get_simple_type_name(parent.child_by_field_name('name'), source_bytes)
            if chained_name in {'ContinueWith', 'Result', 'Wait', 'GetAwaiter', 'ConfigureAwait'}:
                return False
        if ptype in {'expression_statement', 'block', 'method_declaration', 'local_function_statement'}:
            break
        curr = parent
        parent = curr.parent
    return True

def is_disposable_properly_managed(creation_node: tree_sitter.Node, source_bytes: bytes) -> bool:
    if find_ancestor(creation_node, {'using_statement', 'return_statement', 'arrow_expression_clause'}):
        return True

    local_decl = find_ancestor(creation_node, {'local_declaration_statement'})
    if local_decl is not None:
        for child in local_decl.children:
            if child.type == 'using_keyword' or node_text(child, source_bytes).strip() == 'using':
                return True

        var_declarator = (
            creation_node
            if creation_node.type == 'variable_declarator'
            else find_ancestor(creation_node, {'variable_declarator'})
        )
        enclosing_body = find_ancestor(creation_node, {'block'})
        if var_declarator is not None and enclosing_body is not None:
            name_node = var_declarator.child_by_field_name('name')
            var_name = node_text(name_node, source_bytes).strip() if name_node else ''
            if var_name:
                body_src = node_text(enclosing_body, source_bytes)
                if re.search(rf'\b{re.escape(var_name)}\.(?:Dispose|DisposeAsync)\s*\(', body_src):
                    return True
                if re.search(rf'\breturn\s+{re.escape(var_name)}\s*;', body_src):
                    return True

    assign = find_ancestor(creation_node, {'assignment_expression'})
    if assign is not None:
        lhs = assign.child_by_field_name('left')
        if lhs is not None and lhs.type in {'identifier', 'member_access_expression'}:
            lhs_text = node_text(lhs, source_bytes).strip()
            if lhs_text.startswith(('_', 'this.')):
                return True

    return False

def classify_role(rel_path: str, base_types: set[str]) -> str:
    lower = rel_path.lower()
    if lower.endswith('.xaml.cs'):
        return 'Code-Behind'
    if 'viewmodel' in lower or 'INotifyPropertyChanged' in base_types or 'ObservableObject' in base_types:
        return 'ViewModel'
    if 'controller' in lower or 'ControllerBase' in base_types or 'Controller' in base_types:
        return 'Controller'
    if 'BackgroundService' in base_types or 'IHostedService' in base_types:
        return 'BackgroundService'
    if 'repository' in lower:
        return 'Repository'
    if 'service' in lower or 'client' in lower:
        return 'Service'
    return 'Class'
# --- END OF CHUNK 4 ---

def has_use_shell_execute_false(inv_node: tree_sitter.Node, source_bytes: bytes) -> bool:
    scope = find_ancestor(inv_node, CALLABLE_SCOPE_NODES) or inv_node.parent
    if scope is None:
        return False
    stack = [scope]
    while stack:
        curr = stack.pop()
        if curr.type == 'assignment_expression':
            lhs = curr.child_by_field_name('left')
            rhs = curr.child_by_field_name('right')
            if lhs is not None and rhs is not None:
                lhs_txt = node_text(lhs, source_bytes).strip()
                rhs_txt = node_text(rhs, source_bytes).strip()
                if lhs_txt.endswith('UseShellExecute') and rhs_txt == 'false':
                    return True
        stack.extend(curr.children)
    return False

def analyze_single_cs(cs_file: Path, root_path: Path, is_wpf_solution: bool = False, is_maui_solution: bool = False, requires_xml_docs: bool = False,) -> tuple[list[dict], int]:
    issues = []
    try:
        rel_path = str(cs_file.relative_to(root_path))
    except ValueError:
        rel_path = str(cs_file)

    is_test_file = bool(re.search(r'(?:Tests?|Specs?|Mock\w*)\.cs$', cs_file.name, re.IGNORECASE))

    try:
        raw = cs_file.read_text(encoding='utf-8')
    except UnicodeDecodeError:
        raw = cs_file.read_text(encoding='utf-8', errors='ignore')
        sev, cat = RULES['DN001']
        issues.append({
            'rule_id': 'DN001',
            'file': rel_path,
            'line': '-',
            'role': 'Class',
            'severity': sev,
            'category': cat,
            'message': 'File is not strictly valid UTF-8; decoded with replacements.',
        })

    lines = raw.splitlines()
    line_count = len(lines)
    file_disabled, suppressions = build_suppression_map(lines)
    if file_disabled:
        return issues, line_count

    source_bytes = raw.encode('utf-8')
    root = get_parser().parse(source_bytes).root_node

    all_base_types = set()
    has_wpf_namespace_ref = False
    wpf_ui_ref_lines: list[int] = []
    stack = [root]
    while stack:
        n = stack.pop()
        if n.type == 'base_list':
            for b in n.named_children:
                all_base_types.add(get_simple_type_name(b, source_bytes))
        elif n.type in {'using_directive', 'qualified_name'}:
            ns_txt = node_text(n, source_bytes)
            if 'System.Windows' in ns_txt:
                has_wpf_namespace_ref = True
                if re.search(r'\bSystem\.Windows\.(?:Controls|MessageBox|Window)\b', ns_txt):
                    wpf_ui_ref_lines.append(node_line(n))
            elif is_maui_solution and re.search(r'\bMicrosoft\.Maui\.Controls\b', ns_txt):
                wpf_ui_ref_lines.append(node_line(n))
        stack.extend(n.children)

    role = classify_role(rel_path, all_base_types)
    is_wpf_context = is_wpf_solution or role in {'ViewModel', 'Code-Behind'} or has_wpf_namespace_ref

    def add_issue(rule_id: str, line: int, message: str, severity_override: str | None = None):
        sev, cat = RULES[rule_id]
        sev = severity_override or sev
        if isinstance(line, int):
            sup_toks = suppressions.get(line)
            if sup_toks and ('*' in sup_toks or rule_id.lower() in sup_toks or cat.lower() in sup_toks):
                return
        issues.append({
            'rule_id': rule_id,
            'file': rel_path,
            'line': str(line),
            'role': role,
            'severity': sev,
            'category': cat,
            'message': message,
        })

    if len(lines) > 600:
        add_issue('DN002', 1, f'File has {len(lines)} lines; consider splitting into smaller, focused classes.')
        
    if role == 'ViewModel':
        for ref_line in sorted(set(wpf_ui_ref_lines)):
            add_issue('DN058', ref_line, 'ViewModel references UI types or MessageBox directly; inject a dialog/navigation service.')

    type_stack: list[TypeScope] = []
    method_stack: list[MethodScope] = []
    callable_stack: list[CallableScope] = []
    loop_depth = 0

    def finalize_type(ts: TypeScope):
        if ts.disposable_fields and 'IDisposable' not in ts.base_types and 'IAsyncDisposable' not in ts.base_types:
            fname, ftype = ts.disposable_fields[0]
            add_issue('DN005', ts.line, f"Type '{ts.name}' owns disposable field '{fname}' ({ftype}) without implementing IDisposable.")

        if re.search(r'(?:Singleton|Cache)', ts.name, re.IGNORECASE) and ts.holds_dbcontext:
            add_issue('DN006', ts.line, f"Type '{ts.name}' appears to be a Singleton/Cache holding a scoped DbContext (captive dependency risk).")

        cleanup_leaves = {t.split('.')[-1] for t in ts.cleanup_unsubscribed_targets}
        any_unsub_leaves = {t.split('.')[-1] for t in ts.unsubscribed_targets}
        for target, first_line in ts.subscribed_events.items():
            leaf = target.split('.')[-1]
            if target in ts.cleanup_unsubscribed_targets or leaf in cleanup_leaves:
                continue
            if target in ts.unsubscribed_targets or leaf in any_unsub_leaves:
                add_issue('DN007', first_line, f"Subscribes to '{target}' with '+='; '-=' exists in '{ts.name}' but outside Dispose/Unloaded cleanup.")
            else:
                add_issue('DN007', first_line, f"Subscribes to '{target}' with '+=' without a matching '-=' unsubscription in '{ts.name}'.")

        if ts.messenger_reg_line is not None and not ts.has_messenger_unreg:
            add_issue('DN008', ts.messenger_reg_line, f"Registers message handler with Messenger in '{ts.name}' without calling Unregister/UnregisterAll.")

        if ts.timer_lines and not ts.has_stop_or_dispose:
            add_issue('DN009', ts.timer_lines[0], f"Instantiates a timer in '{ts.name}' without calling Stop() or Dispose().")

        if ts.freezable_lines and not ts.has_freeze_call:
            for fline in ts.freezable_lines:
                add_issue('DN010', fline, 'Freezable WPF object (Brush/Pen/Geometry) created in C# without .Freeze(); freezing improves rendering performance and thread safety.')

        if ts.xml_doc_lines and not ts.has_xml_resolver_null:
            for xline in ts.xml_doc_lines:
                add_issue('DN011', xline, 'XmlDocument created without setting XmlResolver = null (potential XXE vulnerability).')
        
        if ('IDisposable' in ts.base_types or 'IAsyncDisposable' in ts.base_types) and ts.has_dispose_method:
            if ts.has_finalizer_or_virtual_dispose and not ts.has_gc_suppress_finalize:
                add_issue('DN063', ts.line, f"Type '{ts.name}' declares a finalizer or virtual Dispose(bool) without calling GC.SuppressFinalize(this) in Dispose().")

            for fname, ftype in ts.disposable_fields:
                if fname not in ts.disposed_fields:
                    add_issue('DN064', ts.line, f"Type '{ts.name}' implements IDisposable but never disposes owned field '{fname}' ({ftype}).")
        
        if ts.async_disposable_fields and 'IDisposable' in ts.base_types and 'IAsyncDisposable' not in ts.base_types:
            fname, ftype = ts.async_disposable_fields[0]
            add_issue('DN065', ts.line, f"Type '{ts.name}' owns async-disposable field '{fname}' ({ftype}); implement IAsyncDisposable (DisposeAsync) alongside IDisposable.")
            
        if ts.binding_set_line is not None and not ts.has_binding_clear:
            add_issue(
                'DN066',
                ts.binding_set_line,
                f"Calls BindingOperations.SetBinding in '{ts.name}' without calling ClearBinding or ClearAllBindings in Unloaded/Dispose cleanup.",
            )

    def finalize_method(ms: MethodScope):
        if role == 'BackgroundService' and ms.leaf_name == 'ExecuteAsync' and not ms.has_try:
            add_issue('DN015', ms.line, 'BackgroundService.ExecuteAsync has no try/catch; an unhandled exception will crash the .NET host process.')
        if ms.is_async and not ms.has_await:
            add_issue('DN016', ms.line, f"Method '{ms.name}' is marked async but contains no await.")
        if ms.complexity >= 15:
            add_issue('DN017', ms.line, f"Method '{ms.name}' has high cyclomatic complexity ({ms.complexity}); split into helpers.")
        elif ms.complexity >= 10:
            add_issue('DN018', ms.line, f"Method '{ms.name}' has elevated cyclomatic complexity ({ms.complexity}).")
        if ms.body_lines > 60:
            add_issue('DN019', ms.line, f"Method '{ms.name}' spans {ms.body_lines} lines; consider decomposing.")
        if ms.is_async and ms.ret_text == 'void' and not ms.looks_like_event_handler:
            add_issue('DN020', ms.line, f"'{ms.name}' is async void; exceptions cannot be awaited. Return Task instead.")

        returns_task = ms.ret_text in {'Task', 'ValueTask'} or ms.ret_text.startswith(('Task<', 'ValueTask<', 'IAsyncEnumerable<'))
        if (ms.is_async or returns_task) and not ms.looks_like_event_handler and not ms.is_override and ms.leaf_name not in ASYNC_SUFFIX_EXEMPT_NAMES and not ms.leaf_name.endswith('Async'):
            add_issue('DN021', ms.line, f"Async method '{ms.name}' does not end with the 'Async' suffix (e.g., '{ms.leaf_name}Async').")
        if (
            (ms.is_async or returns_task)
            and ms.access == 'public'
            and role in {'Service', 'Repository'}
            and not (is_maui_solution and ms.has_maui_ui_call)
            and 'CancellationToken' not in ms.params_text
        ):
            add_issue('DN022', ms.line, f"Async method '{ms.name}' does not accept a CancellationToken.")
        if ms.access == 'public' and requires_xml_docs and not has_xml_doc(lines, ms.line):
            add_issue('DN023', ms.line, f"Public method '{ms.name}' is missing /// XML documentation.")
        if len(ms.save_changes_lines) >= 2:
            add_issue(
                'DN061',
                ms.save_changes_lines[1],
                f"Method '{ms.name}' calls SaveChanges/SaveChangesAsync {len(ms.save_changes_lines)} times; batch into a single unit-of-work call or wrap in an explicit transaction.",
            )

# --- END OF CHUNK 5 ---
    def enter_node(node: tree_sitter.Node):
        nonlocal loop_depth
        ntype = node.type
        lno = node_line(node)
        cur_type = type_stack[-1] if type_stack else None
        cur_method = method_stack[-1] if method_stack else None
        cur_callable = callable_stack[-1] if callable_stack else None

        if ntype in TYPE_DECL_NODES:
            name_node = node.child_by_field_name('name')
            tname = node_text(name_node, source_bytes).strip() if name_node else '<Anonymous>'
            bases = set()
            has_auth = False
            for ch in node.named_children:
                if ch.type == 'base_list':
                    for b in ch.named_children:
                        bases.add(get_simple_type_name(b, source_bytes))
                elif ch.type == 'attribute_list' and re.search(r'\b(?:Authorize|AllowAnonymous)\b', node_text(ch, source_bytes)):
                    has_auth = True

            param_list = node.child_by_field_name('parameters')
            if param_list is not None:
                params = [p for p in param_list.named_children if p.type == 'parameter']
                if len(params) > 5:
                    add_issue('DN003', lno, f"Primary constructor for '{tname}' has {len(params)} dependencies; consider splitting responsibilities.")

            if ('ControllerBase' in bases or 'Controller' in bases) and not has_auth:
                add_issue('DN004', lno, f"Controller '{tname}' has no [Authorize] or [AllowAnonymous] attribute; verify endpoint access rules.")

            type_stack.append(TypeScope(name=tname, line=lno, base_types=bases))
            return

        if ntype == 'method_declaration':
            name_node = node.child_by_field_name('name')
            mname = node_text(name_node, source_bytes).strip() if name_node else '<Method>'
            leaf = mname.split('.')[-1]
            mods = get_modifiers(node, source_bytes)
            access = next((m for m in ('public', 'protected', 'internal', 'private') if m in mods), 'private')
            ret_node = node.child_by_field_name('returns')
            ret_txt = node_text(ret_node, source_bytes).strip() if ret_node else ''
            params_node = node.child_by_field_name('parameters')
            params_txt = node_text(params_node, source_bytes) if params_node else ''
            body_node = node.child_by_field_name('body') or next((c for c in node.named_children if c.type == 'arrow_expression_clause'), None)
            blines = ((body_node.end_point[0] - body_node.start_point[0]) + 1) if body_node else 0

            ms = MethodScope(
                name=mname, leaf_name=leaf, line=lno,
                is_async='async' in mods, is_override='override' in mods,
                access=access, ret_text=ret_txt, params_text=params_txt,
                looks_like_event_handler='EventArgs' in params_txt, body_lines=blines,
            )
            method_stack.append(ms)
            callable_stack.append(CallableScope(
                kind='method',
                leaf_name=leaf,
                is_cleanup_method=leaf in CLEANUP_METHOD_NAMES,
            ))
            
            if cur_type is not None:
                if leaf in {'Dispose', 'DisposeAsync', 'DisposeManagedResources'}:
                    cur_type.has_dispose_method = True
                if leaf == 'Dispose' and 'virtual' in mods and 'bool' in params_txt:
                    cur_type.has_finalizer_or_virtual_dispose = True
                    
            return

        if ntype in {'local_function_statement', 'lambda_expression', 'anonymous_method_expression'}:
            lf_name = ''
            if ntype == 'local_function_statement':
                n = node.child_by_field_name('name')
                lf_name = node_text(n, source_bytes).strip() if n else ''
            callable_stack.append(CallableScope(
                kind='local_function' if ntype == 'local_function_statement' else 'lambda',
                leaf_name=lf_name,
                is_cleanup_method=lf_name in CLEANUP_METHOD_NAMES,
            ))
            return

        if ntype == 'constructor_declaration':
            callable_stack.append(CallableScope(kind='constructor', leaf_name='.ctor'))
            if cur_type is not None:
                mods = get_modifiers(node, source_bytes)
                if 'public' in mods or 'internal' in mods:
                    cparams_node = node.child_by_field_name('parameters')
                    if cparams_node:
                        cparams = [p for p in cparams_node.named_children if p.type == 'parameter']
                        if len(cparams) > 5:
                            add_issue('DN003', lno, f"Constructor for '{cur_type.name}' has {len(cparams)} dependencies; consider splitting responsibilities.")
            return
            
        if ntype == 'destructor_declaration':
            callable_stack.append(CallableScope(kind='destructor', leaf_name='Finalize'))
            if cur_type is not None:
                cur_type.has_finalizer_or_virtual_dispose = True
            return

        if ntype in LOOP_NODE_TYPES:
            loop_depth += 1

        # Track try/await strictly on the innermost callable scope (isolates lambdas/local functions)
        if cur_callable is not None:
            if ntype == 'try_statement':
                cur_callable.has_try = True
            elif ntype == 'await_expression':
                cur_callable.has_await = True

        # Cyclomatic complexity still accumulates on the enclosing method
        if cur_method is not None:
            if ntype in COMPLEXITY_NODE_TYPES:
                cur_method.complexity += 1
            elif ntype == 'binary_expression':
                op = node.child_by_field_name('operator')
                if op and node_text(op, source_bytes).strip() in {'&&', '||'}:
                    cur_method.complexity += 1

        # Field declarations: also record DbContext field names on cur_type
        if ntype == 'field_declaration' and cur_type is not None:
            decl = next((ch for ch in node.named_children if ch.type == 'variable_declaration'), None)
            if decl is not None:
                ftype = get_simple_type_name(decl.child_by_field_name('type'), source_bytes)
                for v in decl.named_children:
                    if v.type == 'variable_declarator':
                        vname_node = v.child_by_field_name('name')
                        if vname_node:
                            vname = node_text(vname_node, source_bytes).strip()
                            if ftype.endswith('DbContext'):
                                cur_type.holds_dbcontext = True
                                cur_type.dbcontext_fields.add(vname)
                            if ftype in DISPOSABLE_TYPES:
                                cur_type.disposable_fields.append((vname, ftype))
                            if ftype in ASYNC_DISPOSABLE_TYPES:
                                cur_type.async_disposable_fields.append((vname, ftype))
                            if ftype in {'IServiceProvider', 'IServiceScopeFactory'} and role in {'Service', 'Repository', 'ViewModel', 'Controller'}:
                                add_issue('DN068', lno, f"Injecting '{ftype}' into a {role} hides dependencies (Service Locator anti-pattern); inject concrete interfaces instead.")                

        # Populate per-callable symbol table for local variables (including `var`)
        if ntype == 'variable_declaration':
            decl_type = get_simple_type_name(node.child_by_field_name('type'), source_bytes)
            if decl_type in {'double', 'float'}:
                for v in node.named_children:
                    if v.type == 'variable_declarator':
                        vname_node = v.child_by_field_name('name')
                        if vname_node:
                            vname_txt = node_text(vname_node, source_bytes).strip()
                            if MONETARY_NAME_RE.search(vname_txt) and not NON_MONETARY_SUFFIX_RE.search(vname_txt):
                                add_issue('DN049', lno, f"Avoid '{decl_type}' for monetary variable '{vname_txt}'; use 'decimal' instead.")

            if cur_callable is not None:
                for v in node.named_children:
                    if v.type == 'variable_declarator':
                        vname_node = v.child_by_field_name('name')
                        init_clause = next((c for c in v.named_children if c.type == 'equals_value_clause'), None)
                        init_expr = init_clause.named_children[0] if (init_clause and init_clause.named_children) else None
                        if vname_node:
                            vname = node_text(vname_node, source_bytes).strip()
                            inferred = infer_inferred_type(decl_type, init_expr, source_bytes)
                            if inferred:
                                cur_callable.symbol_table[vname] = inferred
                                if (
                                    inferred in DISPOSABLE_TYPES
                                    and inferred != 'HttpClient'
                                    and (init_expr is None or init_expr.type != 'object_creation_expression')
                                    and not is_disposable_properly_managed(v, source_bytes)
                                ):
                                    add_issue('DN044', lno, f"Disposable resource '{vname}' ({inferred}) created without an inline using declaration/statement or explicit disposal.")

        elif ntype == 'await_expression':
            expr_txt = node_text(node, source_bytes)
            if role in {'Service', 'Repository'} and 'ConfigureAwait' not in expr_txt:
                is_maui_ui_call = is_maui_solution and any(ui_id in expr_txt for ui_id in MAUI_UI_IDENTIFIERS)
                if not is_maui_ui_call:
                    add_issue('DN024', lno, f'Consider appending .ConfigureAwait(false) on awaited calls inside {role} layers.')
            elif role in {'ViewModel', 'Code-Behind'} and 'ConfigureAwait(false)' in expr_txt:
                add_issue('DN025', lno, f'Avoid .ConfigureAwait(false) in {role} if subsequent lines update UI controls or bound properties.')

        elif ntype == 'member_access_expression':
            full_access = node_text(node, source_bytes).strip()
            member_name = get_simple_type_name(node.child_by_field_name('name'), source_bytes)
            if member_name == 'Result' and node.parent and node.parent.type != 'assignment_expression':
                expr_node = node.child_by_field_name('expression')
                expr_txt = node_text(expr_node, source_bytes) if expr_node else ''
                if expr_txt.endswith(')') or 'Task' in expr_txt or 'Async' in expr_txt:
                    msg = 'Sync-over-async (.Result / .Wait / GetResult) will deadlock the WPF Dispatcher UI thread.' if is_wpf_context else 'Sync-over-async (.Result / .Wait / GetResult) can deadlock synchronization contexts or exhaust thread-pool threads.'
                    add_issue('DN026', lno, msg)
            if role in {'Service', 'Repository'} and full_access == 'DateTime.Now':
                if not is_maui_solution and not is_wpf_solution:
                    add_issue('DN027', lno, 'Prefer DateTime.UtcNow or TimeProvider over DateTime.Now in services for timezone safety and testability.')

        elif ntype == 'invocation_expression':
            full_callee, leaf_method = get_invoked_member_chain(node, source_bytes)
            
            if cur_method is not None and any(ui_id in full_callee for ui_id in MAUI_UI_IDENTIFIERS):
                cur_method.has_maui_ui_call = True

            if cur_type is not None:
                if leaf_method in {'Dispose', 'DisposeAsync', 'Stop'}:
                    cur_type.has_stop_or_dispose = True
                if leaf_method == 'Freeze':
                    cur_type.has_freeze_call = True
                if re.search(r'\b(?:WeakReferenceMessenger|StrongReferenceMessenger|Messenger)\.Default\.Register\b', full_callee):
                    if cur_type.messenger_reg_line is None:
                        cur_type.messenger_reg_line = lno
                if leaf_method in {'Unregister', 'UnregisterAll'}:
                    cur_type.has_messenger_unreg = True

            if cur_method is not None and cur_method.is_async:
                if is_wpf_context and full_callee.endswith('Dispatcher.Invoke'):
                    add_issue('DN012', lno, f"Async method '{cur_method.name}' calls synchronous Dispatcher.Invoke; use await Dispatcher.InvokeAsync(...) to prevent deadlocks.")
                if full_callee == 'Thread.Sleep':
                    add_issue('DN013', lno, f"Async method '{cur_method.name}' calls Thread.Sleep; use await Task.Delay(..., cancellationToken).")
                if full_callee.startswith('File.') and leaf_method in SYNC_FILE_METHODS:
                    add_issue('DN014', lno, f"Async method '{cur_method.name}' uses blocking '{full_callee}'; use the *Async equivalent.")
                    
            if cur_type is not None:
                if full_callee == 'GC.SuppressFinalize':
                    cur_type.has_gc_suppress_finalize = True

                # Record which fields get .Dispose() / .DisposeAsync() called inside cleanup methods
                if cur_callable is not None and cur_callable.is_cleanup_method and leaf_method in {'Dispose', 'DisposeAsync'}:
                    recv = full_callee.rsplit('.', 1)[0].removeprefix('this.').rstrip('?')
                    if recv:
                        cur_type.disposed_fields.add(recv)

                # DN066: Dedicated WPF BindingOperations.SetBinding tracking
                if is_wpf_context and full_callee.endswith('BindingOperations.SetBinding'):
                    if cur_type.binding_set_line is None:
                        cur_type.binding_set_line = lno
                elif is_wpf_context and leaf_method in {'ClearBinding', 'ClearAllBindings'}:
                    if cur_callable is not None and cur_callable.is_cleanup_method:
                        cur_type.has_binding_clear = True

            if leaf_method.endswith('Async') and is_async_call_unawaited(node, source_bytes):
                add_issue('DN028', lno, f"Async method '{leaf_method}' appears to be called without 'await' (use '_ = ...' if intentional fire-and-forget).")

            if leaf_method == 'Wait' or full_callee.endswith('GetAwaiter().GetResult'):
                msg = 'Sync-over-async (.Result / .Wait / GetResult) will deadlock the WPF Dispatcher UI thread.' if is_wpf_context else 'Sync-over-async (.Result / .Wait / GetResult) can deadlock synchronization contexts or exhaust thread-pool threads.'
                add_issue('DN026', lno, msg)

            if leaf_method in {'GetService', 'GetRequiredService'}:
                if cs_file.name not in {'App.xaml.cs', 'MauiProgram.cs', 'Program.cs', 'Startup.cs'}:
                    add_issue('DN029', lno, 'Avoid Service Locator calls (GetService/GetRequiredService); prefer explicit constructor injection.')

            if leaf_method == 'ReadToEnd' and re.search(r'\b(?:Request|Response)\.Body\b', full_callee):
                add_issue('DN030', lno, 'Synchronous ReadToEnd() on HttpRequest/HttpResponse.Body throws in Kestrel by default; use ReadToEndAsync().')

            if leaf_method in LINQ_FILTER_OR_EXEC_METHODS:
                func_node = node.child_by_field_name('function')
                if func_node and func_node.type == 'member_access_expression':
                    receiver = func_node.child_by_field_name('expression')
                    if receiver and receiver.type == 'invocation_expression' and get_invoked_member_chain(receiver, source_bytes)[1] in MATERIALIZATION_METHODS:
                        add_issue('DN031', lno, 'Materializing collection (.ToList/.ToArray/.AsEnumerable) before filtering pulls excessive rows into memory; filter before materializing.')

            if leaf_method in WHERE_COMBINABLE_METHODS:
                args_node = node.child_by_field_name('arguments')
                if not args_node or len(args_node.named_children) == 0:
                    func_node = node.child_by_field_name('function')
                    if func_node and func_node.type == 'member_access_expression':
                        receiver = func_node.child_by_field_name('expression')
                        if receiver and receiver.type == 'invocation_expression' and get_invoked_member_chain(receiver, source_bytes)[1] == 'Where':
                            add_issue('DN032', lno, 'Combine .Where(predicate) directly into .FirstOrDefault(predicate) / .Any(predicate) / .Count(predicate).')

            if leaf_method == 'ForEach':
                func_node = node.child_by_field_name('function')
                if func_node and func_node.type == 'member_access_expression':
                    receiver = func_node.child_by_field_name('expression')
                    if receiver and receiver.type == 'invocation_expression' and get_invoked_member_chain(receiver, source_bytes)[1] == 'ToList':
                        add_issue('DN033', lno, 'Avoid .ToList().ForEach(...); use a standard foreach loop to avoid unnecessary list allocation.')

            if leaf_method in {'ToList', 'ToListAsync'} and is_dbcontext_receiver(full_callee, callable_stack, cur_type):
                if not any(tok in full_callee for tok in ('AsNoTracking', '.Where(', '.Take(', '.Select(', '.First', '.Single')):
                    add_issue('DN034', lno, 'Unfiltered DbSet.ToList/ToListAsync loads the entire table with change tracking; add .AsNoTracking() for read-only views or paginate.')

            if full_callee.count('.Include') + full_callee.count('.ThenInclude') >= 2:
                if not (node.parent and node.parent.type == 'member_access_expression') and 'AsSplitQuery' not in full_callee:
                    add_issue('DN035', lno, 'Multiple Include/ThenInclude calls can cause Cartesian explosion; consider .AsSplitQuery() if loading collections.')

            if re.search(r'\b_?logger\.Log(?:Trace|Debug|Information|Warning|Error|Critical)$', full_callee):
                args_node = node.child_by_field_name('arguments')
                if args_node and any(contains_node_type(arg, {'interpolated_string_expression'}) for arg in args_node.named_children):
                    add_issue('DN036', lno, 'Avoid string interpolation ($"...") in ILogger calls; use structured message templates ("User {Id}", id).')

            if re.search(r'\b(?:_?logger\.Log\w+|Console\.Write(?:Line)?)$', full_callee):
                args_node = node.child_by_field_name('arguments')
                if args_node and SENSITIVE_KEYWORDS_RE.search(node_text(args_node, source_bytes)):
                    add_issue('DN037', lno, 'Potential sensitive data (password, token, secret, key) written to logs.')

            if leaf_method in {'FromSqlRaw', 'ExecuteSqlRaw'}:
                args_node = node.child_by_field_name('arguments')
                if args_node and args_node.named_children and contains_node_type(args_node.named_children[0], {'interpolated_string_expression', 'binary_expression'}):
                    add_issue('DN038', lno, 'Possible SQL injection from string concatenation or interpolation; use parameters.')

            if full_callee in {'MD5.Create', 'SHA1.Create'}:
                add_issue('DN039', lno, 'Weak hash algorithm (MD5/SHA1); use SHA256 or a password KDF such as Argon2/PBKDF2.')

            if full_callee == 'Process.Start' and not has_use_shell_execute_false(node, source_bytes):
                add_issue('DN040', lno, 'Process.Start call found; validate arguments and set UseShellExecute = false.')

            if role == 'ViewModel' and (
                full_callee == 'MessageBox.Show'
                or full_callee.endswith('.MessageBox.Show')
                or (is_maui_solution and leaf_method in {'DisplayAlert', 'DisplayAlertAsync', 'DisplayActionSheet', 'DisplayPromptAsync'})
            ):
                add_issue('DN058', lno, 'ViewModel references UI types or MessageBox/DisplayAlert directly; inject a dialog/navigation service.')

            if role == 'Code-Behind' and leaf_method in EF_DB_CALLS:
                add_issue('DN041', lno, 'Code-Behind (.xaml.cs) executes database or HTTP calls directly; move data access to a ViewModel/Service.')

            if loop_depth > 0 and leaf_method in EF_DB_CALLS:
                if leaf_method.endswith('Async') or is_dbcontext_receiver(full_callee, callable_stack, cur_type):
                    add_issue('DN056', lno, f"Potential N+1 query: '{leaf_method}()' executed inside a loop; batch queries outside the loop.")
                    
            if full_callee == 'Task.Run' and role in {'Controller', 'Service', 'Repository'}:
                if is_maui_solution:
                    add_issue(
                        'DN060',
                        lno,
                        f"Consider moving Task.Run from {role} to ViewModel so {role} exposes pure async I/O.",
                        severity_override='INFO',
                    )
                else:
                    add_issue(
                        'DN060',
                        lno,
                        f"Avoid Task.Run inside {role} layers; it steals thread-pool threads under load. Expose true async I/O instead.",
                    )

            if leaf_method in {'SaveChanges', 'SaveChangesAsync'} and cur_method is not None:
                cur_method.save_changes_lines.append(lno)

            if leaf_method == 'AllowAnyOrigin':
                stmt = find_ancestor(node, {'expression_statement', 'argument'})
                if stmt and 'AllowCredentials' in node_text(stmt, source_bytes):
                    add_issue(
                        'DN062',
                        lno,
                        'CORS policy combines AllowAnyOrigin() with AllowCredentials(), which is insecure and rejected by browsers.',
                    )

        elif ntype == 'binary_expression':
            op_node = node.child_by_field_name('operator')
            left_node = node.child_by_field_name('left')
            right_node = node.child_by_field_name('right')
            if op_node and left_node and right_node:
                if node_text(op_node, source_bytes).strip() in {'>', '>=', '==', '!='} and node_text(right_node, source_bytes).strip() == '0' and left_node.type == 'invocation_expression':
                    if get_invoked_member_chain(left_node, source_bytes)[1] == 'Count':
                        add_issue('DN042', lno, 'Use .Any() instead of .Count() comparison to avoid enumerating the entire sequence.')

        elif ntype == 'object_creation_expression':
            created_type = get_simple_type_name(node.child_by_field_name('type'), source_bytes)
            if cur_type is not None:
                if created_type in TIMER_TYPES:
                    cur_type.timer_lines.append(lno)
                if is_wpf_context and created_type in FREEZABLE_TYPES:
                    cur_type.freezable_lines.append(lno)
                if created_type == 'XmlDocument':
                    cur_type.xml_doc_lines.append(lno)

            if created_type == 'Regex' and cur_callable is not None:
                add_issue('DN067', lno, 'Avoid instantiating new Regex(...) inside methods; use [GeneratedRegex] or a static readonly Regex with a match timeout.')
            
            if created_type == 'HttpClient':
                add_issue('DN043', lno, "Direct 'new HttpClient()' can exhaust sockets; prefer IHttpClientFactory or a shared instance.")
            elif created_type in DISPOSABLE_TYPES and not is_disposable_properly_managed(node, source_bytes):
                add_issue('DN044', lno, 'Disposable resource created without an inline using declaration/statement or explicit disposal.')

            if created_type == 'Guid':
                args_node = node.child_by_field_name('arguments')
                if args_node is None or len(args_node.named_children) == 0:
                    add_issue('DN045', lno, 'new Guid() produces Guid.Empty (all zeros); use Guid.NewGuid() or Guid.CreateVersion7() if generating an ID.')
            elif created_type == 'Random':
                stmt = find_ancestor(node, {'local_declaration_statement', 'expression_statement', 'field_declaration'})
                if stmt and SENSITIVE_RANDOM_RE.search(node_text(stmt, source_bytes)):
                    add_issue('DN046', lno, 'System.Random is not cryptographically secure; use System.Security.Cryptography.RandomNumberGenerator.')
            elif created_type in {'MD5CryptoServiceProvider', 'SHA1CryptoServiceProvider'}:
                add_issue('DN039', lno, 'Weak hash algorithm (MD5/SHA1); use SHA256 or a password KDF such as Argon2/PBKDF2.')
            elif created_type == 'BinaryFormatter':
                add_issue('DN047', lno, 'BinaryFormatter is unsafe for deserialization; use System.Text.Json instead.')
            elif created_type == 'SqlCommand':
                args_node = node.child_by_field_name('arguments')
                if args_node and args_node.named_children and contains_node_type(args_node.named_children[0], {'interpolated_string_expression', 'binary_expression'}):
                    add_issue('DN038', lno, 'Possible SQL injection from string concatenation or interpolation; use parameters.')
# --- END OF CHUNK 7 ---
        elif ntype == 'lock_statement':
            lock_expr = next((ch for ch in node.named_children if ch.type != 'block'), None)
            if lock_expr and lock_expr.type in {'this_expression', 'typeof_expression'}:
                add_issue('DN050', lno, 'Avoid lock(this) or lock(typeof(...)); lock on a private dedicated object instead.')

        elif ntype == 'catch_clause':
            body = node.child_by_field_name('body')
            if body and len(body.named_children) == 0:
                add_issue('DN051', lno, 'Empty catch block swallows exceptions silently.')

        elif ntype == 'throw_statement':
            if len(node.named_children) == 1 and node.named_children[0].type == 'identifier':
                add_issue('DN052', lno, "Rethrowing caught exception variable ('throw ex;') resets the original stack trace; use bare 'throw;'.")

        elif ntype == 'string_literal':
            lit_text = node_text(node, source_bytes)
            if HTTP_UNSAFE_RE.search(lit_text):
                add_issue('DN053', lno, 'Unencrypted http:// URL detected; prefer https:// for external endpoints.')

            if not is_test_file and len(lit_text) >= 8:
                parent_assign = find_ancestor(node, {'assignment_expression', 'variable_declarator'})
                if parent_assign:
                    lhs_txt = node_text(parent_assign, source_bytes).split('=')[0].strip()
                    var_ident = lhs_txt.split()[-1].split('.')[-1]
                    if SECRET_VAR_RE.search(var_ident) and not SAFE_KEY_NAME_RE.search(var_ident):
                        raw_inner = lit_text.strip('"$@')
                        inner_val = raw_inner.lower()
                        if (
                            ' ' not in raw_inner
                            and len(raw_inner) >= 8
                            and not any(tok in inner_val for tok in ('example', 'placeholder', 'changeme', 'your_', 'enter '))
                        ):
                            add_issue('DN054', lno, f"Possible hardcoded secret in '{var_ident}'; move to configuration or a vault.")
                            
            if not is_test_file and CONN_STR_LITERAL_RE.search(lit_text):
                add_issue(
                    'DN059',
                    lno,
                    'Hardcoded database/storage connection string with credentials detected; move to User Secrets, environment variables, or Key Vault.',
                )
                
        elif ntype == 'assignment_expression':
            op_node = node.child_by_field_name('operator')
            lhs = node.child_by_field_name('left')
            rhs = node.child_by_field_name('right')
            if op_node and lhs and rhs:
                op_txt = node_text(op_node, source_bytes).strip()
                lhs_txt = node_text(lhs, source_bytes).strip()
                rhs_txt = node_text(rhs, source_bytes).strip()

                if cur_type is not None:
                    leaf = lhs_txt.split('.')[-1]
                    if op_txt == '+=':
                        is_lambda = rhs.type in {'lambda_expression', 'anonymous_method_expression'}
                        is_handler_ref = (
                            leaf[:1].isupper()
                            and leaf.lower() not in NUMERIC_VAR_NAMES
                            and rhs.type in {'identifier', 'member_access_expression', 'object_creation_expression'}
                        )
                        if is_lambda or is_handler_ref:
                            cur_type.subscribed_events.setdefault(lhs_txt, lno)
                    elif op_txt == '-=':
                        # Tracks both any '-=' in the class AND whether it happened in Dispose/Unloaded
                        cur_type.unsubscribed_targets.add(lhs_txt)
                        if cur_callable is not None and cur_callable.is_cleanup_method:
                            cur_type.cleanup_unsubscribed_targets.add(lhs_txt)
                    elif lhs_txt.endswith('XmlResolver') and rhs_txt == 'null':
                        cur_type.has_xml_resolver_null = True

                # Replaces DN055 (checks for literal => true or return true instead of substring 'true')
                if 'ServerCertificateCustomValidationCallback' in lhs_txt:
                    if rhs.type in {'lambda_expression', 'anonymous_method_expression'} and re.search(r'(?:=>|\breturn)\s*true\b', rhs_txt):
                        add_issue('DN055', lno, 'TLS certificate validation appears bypassed; do not unconditionally return true.')

                if lhs_txt.endswith('CommandText') and contains_node_type(rhs, {'interpolated_string_expression', 'binary_expression'}):
                    add_issue('DN038', lno, 'Possible SQL injection from string concatenation or interpolation; use parameters.')

                if loop_depth > 0 and op_txt == '+=' and lhs_txt.split('.')[-1].lower() not in NUMERIC_VAR_NAMES:
                    has_string_rhs = contains_node_type(rhs, {'string_literal', 'interpolated_string_expression', 'verbatim_string_literal'}) or 'string.Format' in rhs_txt
                    if has_string_rhs:
                        add_issue('DN057', lno, f"String concatenation '+=' on '{lhs_txt}' inside a loop allocates repeated strings; use StringBuilder.")
# --- END OF CHUNK 8A ---
    def exit_node(node: tree_sitter.Node):
        nonlocal loop_depth
        ntype = node.type
        if ntype in TYPE_DECL_NODES and type_stack:
            finalize_type(type_stack.pop())
        elif ntype == 'method_declaration' and method_stack:
            ms = method_stack.pop()
            if callable_stack:
                cs = callable_stack.pop()
                ms.has_try = cs.has_try
                ms.has_await = cs.has_await
            finalize_method(ms)
        elif ntype in (CALLABLE_SCOPE_NODES - {'method_declaration'}) and callable_stack:
            callable_stack.pop()
        elif ntype in LOOP_NODE_TYPES:
            loop_depth = max(0, loop_depth - 1)

    # Iterative single-pass pre/post-order AST traversal
    traversal_stack = [(root, False)]
    while traversal_stack:
        curr, is_exit = traversal_stack.pop()
        if is_exit:
            exit_node(curr)
        else:
            enter_node(curr)
            traversal_stack.append((curr, True))
            for child in reversed(curr.children):
                traversal_stack.append((child, False))

    return issues, line_count

HEALTH_FACTOR_MAP = {
    'Reliability': {
        'Async / Reliability', 'Deadlock', 'Memory Leak',
        'WPF / Memory Leak', 'Dispose Pattern', 'Correctness', 'Race Condition',
    },
    'Security Vulnerabilities': {
        'Security', 'Performance / Security',
    },
    'Maintainability': {
        'Maintainability', 'Architecture', 'Complexity', 'Code Quality',
        'Naming Convention', 'Documentation', 'EF Core / LINQ', 'Performance',
        'WPF / Performance', 'WPF / UI Threading', 'Logging / Performance',
        'Dependency Injection', 'CancellationToken', 'Encoding',
    },
}

SEVERITY_REMEDIATION_MINS = {'INFO': 2, 'WARNING': 10, 'ERROR': 20, 'CRITICAL': 40}

GRADE_RANK = {'A': 1, 'B': 2, 'C': 3, 'D': 4, 'E': 5}

def grade_passes(actual: str, min_allowed: str) -> bool:
    return GRADE_RANK.get(actual, 5) <= GRADE_RANK.get(min_allowed.upper(), 1)

def compute_health_ratings(
    issues: list[dict],
    total_lines: int,
    max_debt_ratio: float = 10.0,
    max_hotspots: int = 5,
    min_reliability_grade: str = 'B',
    min_security_grade: str = 'A',
    allow_critical: bool = False,
) -> dict[str, dict]:
    # 1. Reliability
    rel_issues = [i for i in issues if i['category'] in HEALTH_FACTOR_MAP['Reliability']]
    rel_sevs = {i['severity'] for i in rel_issues}
    if 'CRITICAL' in rel_sevs:
        rel_grade = 'E'
    elif 'ERROR' in rel_sevs:
        rel_grade = 'D'
    elif 'WARNING' in rel_sevs:
        rel_grade = 'C'
    elif 'INFO' in rel_sevs:
        rel_grade = 'B'
    else:
        rel_grade = 'A'

    # 2. Security Vulnerabilities
    sec_vulns = [
        i for i in issues
        if i['category'] in HEALTH_FACTOR_MAP['Security Vulnerabilities']
        and i['severity'] in {'CRITICAL', 'ERROR'}
    ]
    sec_sevs = {i['severity'] for i in sec_vulns}
    sec_vuln_grade = 'E' if 'CRITICAL' in sec_sevs else ('D' if 'ERROR' in sec_sevs else 'A')

    # 3. Security Review
    sec_hotspots = [
        i for i in issues
        if i['category'] in HEALTH_FACTOR_MAP['Security Vulnerabilities']
        and i['severity'] in {'WARNING', 'INFO'}
    ]
    if not sec_hotspots:
        sec_rev_grade = 'A'
    elif len(sec_hotspots) <= 2:
        sec_rev_grade = 'B'
    elif len(sec_hotspots) <= 5:
        sec_rev_grade = 'C'
    elif len(sec_hotspots) <= 10:
        sec_rev_grade = 'D'
    else:
        sec_rev_grade = 'E'

    # 4. Maintainability (Technical Debt Ratio)
    maint_issues = [i for i in issues if i['category'] in HEALTH_FACTOR_MAP['Maintainability']]
    debt_mins = sum(SEVERITY_REMEDIATION_MINS.get(i['severity'], 5) for i in maint_issues)
    dev_mins = max(total_lines * 1.5, 30)
    sqale_ratio = (debt_mins / dev_mins) * 100
    if sqale_ratio <= 5.0:
        maint_grade = 'A'
    elif sqale_ratio <= 10.0:
        maint_grade = 'B'
    elif sqale_ratio <= 20.0:
        maint_grade = 'C'
    elif sqale_ratio <= 50.0:
        maint_grade = 'D'
    else:
        maint_grade = 'E'

    # 5. Releasability (Evaluated against custom Quality Gate thresholds)
    gate_failures = []
    if not allow_critical and any(i['severity'] == 'CRITICAL' for i in issues):
        gate_failures.append('Critical issue found')
    if not grade_passes(rel_grade, min_reliability_grade):
        gate_failures.append(f'Reliability {rel_grade} < {min_reliability_grade}')
    if not grade_passes(sec_vuln_grade, min_security_grade):
        gate_failures.append(f'Security {sec_vuln_grade} < {min_security_grade}')
    if sqale_ratio > max_debt_ratio:
        gate_failures.append(f'Debt {sqale_ratio:.1f}% > {max_debt_ratio:.1f}%')
    if len(sec_hotspots) > max_hotspots:
        gate_failures.append(f'Hotspots {len(sec_hotspots)} > {max_hotspots}')

    releasable = len(gate_failures) == 0
    rel_gate_grade = 'A' if releasable else 'E'
    gate_detail = 'Passed Gate' if releasable else f"Failed ({'; '.join(gate_failures)})"

    return {
        'Releasability': {'grade': rel_gate_grade, 'detail': gate_detail},
        'Reliability': {'grade': rel_grade, 'detail': f'{len(rel_issues)} issue(s)'},
        'Security Vulnerabilities': {'grade': sec_vuln_grade, 'detail': f'{len(sec_vulns)} vulnerability(s)'},
        'Security Review': {'grade': sec_rev_grade, 'detail': f'{len(sec_hotspots)} hotspot(s)'},
        'Maintainability': {'grade': maint_grade, 'detail': f'{debt_mins}m tech debt ({sqale_ratio:.1f}%)'},
    }

def generate_html_report(issues, target_path, file_count, total_lines, health, output_path):
    counts = Counter(i['severity'] for i in issues)
    categories = sorted({i['category'] for i in issues})
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    health_cards_html = ''.join(
        f"""
        <div class="health-card">
            <h3>{html.escape(factor)}</h3>
            <div class="grade-circle grade-{data['grade']}">{data['grade']}</div>
            <div class="health-detail">{html.escape(data['detail'])}</div>
        </div>
        """
        for factor, data in health.items()
    )

    category_options = '\n'.join(
        f'<option value="{html.escape(cat)}">{html.escape(cat)}</option>'
        for cat in categories
    )

    rows_html = ''
    for item in issues:
        sev = item['severity']
        cat = item['category']
        rid = item['rule_id']
        rows_html += f"""
        <tr data-severity="{sev}" data-category="{html.escape(cat)}">
            <td><span class="badge {sev.lower()}">{sev}</span></td>
            <td class="line-col">{html.escape(rid)}</td>
            <td>{html.escape(item['role'])}</td>
            <td class="file-col">{html.escape(item['file'])}</td>
            <td class="line-col">{html.escape(item['line'])}</td>
            <td>{html.escape(cat)}</td>
            <td>{html.escape(item['message'])}</td>
        </tr>
        """

    if not issues:
        rows_html = (
            '<tr><td colspan="7" style="text-align:center; padding: 24px;">'
            'No issues detected across the C# files!</td></tr>'
        )

    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>C# Solution Audit Report (AST)</title>
<style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f8fafc; color: #1e293b; margin: 0; padding: 24px; }}
    .container {{ max-width: 1280px; margin: auto; }}
    .header {{ background: #0f172a; color: white; padding: 20px 24px; border-radius: 8px; margin-bottom: 20px; }}
    .header h1 {{ margin: 0 0 6px 0; font-size: 22px; }}
    .header p {{ margin: 0; color: #94a3b8; font-size: 13px; }}
    .cards {{ display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; margin-bottom: 20px; }}
    .card {{ background: white; padding: 16px; border-radius: 8px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); border-left: 4px solid #cbd5e1; }}
    .card.critical {{ border-color: #991b1b; }}
    .card.error {{ border-color: #dc2626; }}
    .card.warning {{ border-color: #d97706; }}
    .card.info {{ border-color: #2563eb; }}
    .card h3 {{ margin: 0; font-size: 12px; text-transform: uppercase; color: #64748b; }}
    .card .num {{ font-size: 26px; font-weight: bold; margin-top: 4px; }}
    .controls {{ display: flex; gap: 10px; margin-bottom: 16px; }}
    input[type="text"] {{ flex: 1; padding: 10px 14px; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 14px; }}
    select {{ padding: 10px 14px; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 14px; background: white; }}
    table {{ width: 100%; border-collapse: collapse; background: white; border-radius: 8px; overflow: hidden; box-shadow: 0 1px 3px rgba(0,0,0,0.08); }}
    th {{ background: #f1f5f9; text-align: left; padding: 12px 14px; font-size: 12px; text-transform: uppercase; color: #475569; border-bottom: 1px solid #e2e8f0; }}
    td {{ padding: 12px 14px; border-bottom: 1px solid #f1f5f9; font-size: 14px; vertical-align: top; }}
    tr:hover {{ background: #f8fafc; }}
    .file-col {{ font-family: Consolas, monospace; font-weight: 600; color: #334155; }}
    .line-col {{ font-family: Consolas, monospace; color: #64748b; }}
    .badge {{ padding: 3px 8px; border-radius: 4px; font-size: 11px; font-weight: bold; color: white; }}
    .badge.critical {{ background: #991b1b; }}
    .badge.error {{ background: #dc2626; }}
    .badge.warning {{ background: #d97706; }}
    .badge.info {{ background: #2563eb; }}
    .health-grid {{ display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; margin-bottom: 20px; }}
    .health-card {{ background: white; padding: 16px; border-radius: 8px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); text-align: center; }}
    .health-card h3 {{ margin: 0 0 12px 0; font-size: 13px; color: #334155; text-align: left; }}
    .grade-circle {{ width: 56px; height: 56px; border-radius: 50%; display: inline-flex; align-items: center; justify-content: center; font-size: 26px; font-weight: bold; color: white; margin-bottom: 10px; }}
    .grade-A {{ background: #00aa00; }}
    .grade-B {{ background: #80cc00; }}
    .grade-C {{ background: #f59e0b; }}
    .grade-D {{ background: #ea580c; }}
    .grade-E {{ background: #d4333f; }}
    .health-detail {{ font-size: 12px; color: #64748b; }}
</style>
</head>
<body>
<div class="container">
    <div class="header">
        <h1>C# Static Analysis Report (Tree-sitter AST)</h1>
        <p>Target: {html.escape(str(target_path))} &bull; Scanned {file_count} C# file(s) &bull; Generated {timestamp}</p>
    </div>
    <div class="health-grid">{health_cards_html}</div>
    <div class="cards">
        <div class="card"><h3>Total Issues</h3><div class="num">{len(issues)}</div></div>
        <div class="card critical"><h3>Critical</h3><div class="num">{counts['CRITICAL']}</div></div>
        <div class="card error"><h3>Errors</h3><div class="num">{counts['ERROR']}</div></div>
        <div class="card warning"><h3>Warnings</h3><div class="num">{counts['WARNING']}</div></div>
        <div class="card info"><h3>Info</h3><div class="num">{counts['INFO']}</div></div>
    </div>
    <div class="controls">
        <input type="text" id="searchInput" onkeyup="debouncedFilter()" placeholder="Filter by rule, role, file, category, or message...">
        <select id="severityFilter" onchange="filterTable()">
            <option value="ALL">All Severities</option>
            <option value="CRITICAL">Critical Only</option>
            <option value="ERROR">Errors Only</option>
            <option value="WARNING">Warnings Only</option>
            <option value="INFO">Info Only</option>
        </select>
        <select id="categoryFilter" onchange="filterTable()">
            <option value="ALL">All Categories</option>
            {category_options}
        </select>
    </div>
    <table id="issuesTable">
        <thead>
            <tr>
                <th>Severity</th>
                <th>Rule</th>
                <th>Role</th>
                <th>File</th>
                <th>Line</th>
                <th>Category</th>
                <th>Description</th>
            </tr>
        </thead>
        <tbody>{rows_html}</tbody>
    </table>
</div>
<script>
let filterTimer = null;
function debouncedFilter() {{
    clearTimeout(filterTimer);
    filterTimer = setTimeout(filterTable, 150);
}}
function filterTable() {{
    const search = document.getElementById("searchInput").value.toLowerCase();
    const severity = document.getElementById("severityFilter").value;
    const category = document.getElementById("categoryFilter").value;
    const rows = document.querySelectorAll("#issuesTable tbody tr");
    rows.forEach(row => {{
        const matchesSev = (severity === "ALL" || row.getAttribute("data-severity") === severity);
        const matchesCat = (category === "ALL" || row.getAttribute("data-category") === category);
        const matchesText = row.innerText.toLowerCase().includes(search);
        row.style.display = (matchesSev && matchesCat && matchesText) ? "" : "none";
    }});
}}
</script>
</body>
</html>
"""
    Path(output_path).write_text(html_content, encoding='utf-8')
# --- END OF CHUNK 8C ---
def generate_sarif_report(issues, root_path, output_path):
    rules_by_id = {}
    results = []

    for item in issues:
        rule_id = item['rule_id']
        if rule_id not in rules_by_id:
            rules_by_id[rule_id] = {
                'id': rule_id,
                'name': f"{rule_id}_{item['category'].replace(' ', '').replace('/', '')}",
                'shortDescription': {'text': f"[{rule_id}] {item['category']} check"},
                'defaultConfiguration': {'level': SARIF_LEVEL_MAP.get(item['severity'], 'warning')},
            }

        rel_uri = item['file'].replace('\\', '/')
        try:
            line_num = max(1, int(item['line']))
        except (ValueError, TypeError):
            line_num = 1

        results.append({
            'ruleId': rule_id,
            'level': SARIF_LEVEL_MAP.get(item['severity'], 'warning'),
            'message': {'text': f"[{item['severity']}] [{rule_id}] [{item['role']}] {item['message']}"},
            'locations': [{
                'physicalLocation': {
                    'artifactLocation': {'uri': rel_uri, 'uriBaseId': '%SRCROOT%'},
                    'region': {'startLine': line_num, 'startColumn': 1},
                }
            }],
        })

    root_uri = root_path.resolve().as_uri()
    if not root_uri.endswith('/'):
        root_uri += '/'

    sarif_log = {
        'version': '2.1.0',
        '$schema': 'https://json.schemastore.org/sarif-2.1.0.json',
        'runs': [{
            'tool': {
                'driver': {
                    'name': 'DotNet C# Static Analyzer (AST)',
                    'version': '8.0.0',
                    'rules': list(rules_by_id.values()),
                }
            },
            'originalUriBaseIds': {'%SRCROOT%': {'uri': root_uri}},
            'results': results,
        }],
    }
    Path(output_path).write_text(json.dumps(sarif_log, indent=2), encoding='utf-8')

def print_rules_table():
    print(f"{'Rule ID':<10} {'Severity':<10} {'Category'}")
    print('-' * 45)
    for rule_id, (sev, cat) in sorted(RULES.items()):
        print(f'{rule_id:<10} {sev:<10} {cat}')

def scan_csharp_solution(
    solution_or_dir,
    output_path='csharp_audit_report.html',
    report_format='html',
    open_browser=True,
    fail_on='CRITICAL',
    min_severity='INFO',
    ignore_categories=None,
    ignore_rules=None,
    max_debt_ratio=10.0,
    max_hotspots=5,
    min_reliability_grade='B',
    min_security_grade='A',
    allow_critical=False,
    fail_on_grade='None',
    git_diff_ref=None,
):
    root_path, cs_files, is_wpf_solution, is_maui_solution, requires_xml_docs = resolve_cs_files(solution_or_dir, git_diff_ref=git_diff_ref)
    if root_path is None:
        print(f'[CRITICAL] Path not found: {solution_or_dir}', flush=True)
        return 1

    total_files = len(cs_files)
    if total_files == 0:
        print(f'No .cs files found for {solution_or_dir}', flush=True)
        return 0

    min_sev_val = SEVERITY_ORDER.get(min_severity.upper(), 1)
    ignored_cats = {c.strip().lower() for c in (ignore_categories or []) if c.strip()}
    ignored_rids = {r.strip().upper() for r in (ignore_rules or []) if r.strip()}
    mode_label = '.NET MAUI' if is_maui_solution else ('WPF + .NET Core' if is_wpf_solution else '.NET Core / C#')
    print(f'Scanning {total_files} C# file(s) [{mode_label} AST mode | Min Severity: {min_severity}]...\n', flush=True)

    all_issues = []
    total_lines = 0
    ordered_results = [None] * total_files

    with ThreadPoolExecutor() as executor:
        future_to_idx = {
            executor.submit(analyze_single_cs, cs_file, root_path, is_wpf_solution, is_maui_solution, requires_xml_docs): idx
            for idx, cs_file in enumerate(cs_files)
        }
        completed_count = 0
        for future in as_completed(future_to_idx):
            idx = future_to_idx[future]
            completed_count += 1
            print(f'[{completed_count}/{total_files}] Scanned {cs_files[idx].name}...', flush=True)
            ordered_results[idx] = future.result()

    print('\n--- Audit Findings ---\n', flush=True)
    for result in ordered_results:
        if not result:
            continue
        file_issues, file_lines = result
        total_lines += file_lines
        if not file_issues:
            continue
        for issue in file_issues:
            if SEVERITY_ORDER.get(issue['severity'], 0) < min_sev_val:
                continue
            if issue['category'].lower() in ignored_cats:
                continue
            if issue['rule_id'].upper() in ignored_rids:
                continue
            all_issues.append(issue)
            print(
                f"[{issue['severity']}] [{issue['rule_id']}] [{issue['role']}] {issue['file']}"
                f" (Line {issue['line']}): {issue['message']}",
                flush=True,
            )

    health = compute_health_ratings(
        all_issues,
        total_lines,
        max_debt_ratio=max_debt_ratio,
        max_hotspots=max_hotspots,
        min_reliability_grade=min_reliability_grade,
        min_security_grade=min_security_grade,
        allow_critical=allow_critical,
    )

    print('\n--- Quality Gate Summary ---', flush=True)
    for factor, data in health.items():
        print(f"  {factor:<25}: [{data['grade']}] {data['detail']}", flush=True)

    fmt = report_format.lower()
    base_out = Path(output_path).resolve()
    if fmt == 'html':
        html_file = base_out if base_out.suffix.lower() == '.html' else base_out.with_suffix('.html')
        generate_html_report(all_issues, solution_or_dir, total_files, total_lines, health, html_file)
        print(f'\nDone! Total issues: {len(all_issues)}. HTML report saved to: {html_file}', flush=True)
        if open_browser:
            webbrowser.open(html_file.as_uri())
    elif fmt == 'sarif':
        sarif_file = base_out if base_out.suffix.lower() == '.sarif' else base_out.with_suffix('.sarif')
        generate_sarif_report(all_issues, root_path, sarif_file)
        print(f'\nDone! Total issues: {len(all_issues)}. SARIF report saved to: {sarif_file}', flush=True)
    elif fmt == 'both':
        html_file = base_out.with_suffix('.html')
        sarif_file = base_out.with_suffix('.sarif')
        generate_html_report(all_issues, solution_or_dir, total_files, total_lines, health, html_file)
        generate_sarif_report(all_issues, root_path, sarif_file)
        print(f'\nDone! Total issues: {len(all_issues)}.\n  HTML: {html_file}\n  SARIF: {sarif_file}', flush=True)
        if open_browser:
            webbrowser.open(html_file.as_uri())

    # 1. Check grade-based Quality Gate failure (--fail-on-grade)
    if fail_on_grade != 'None':
        fail_rank = GRADE_RANK.get(fail_on_grade.upper(), 5)
        for factor, data in health.items():
            if GRADE_RANK.get(data['grade'], 1) >= fail_rank:
                print(f"\n[QUALITY GATE FAILED] {factor} received grade '{data['grade']}' (threshold: fail on '{fail_on_grade}' or worse).", flush=True)
                return 1

    # 2. Check severity-based failure (--fail-on)
    if fail_on == 'None':
        return 0
    threshold = SEVERITY_ORDER.get(fail_on.upper(), 4)
    return 1 if any(SEVERITY_ORDER.get(i['severity'], 0) >= threshold for i in all_issues) else 0

def parse_args():
    default_path = r'C:\Users\bramha\Downloads\SendBillz-master\SendBillz'
    parser = argparse.ArgumentParser(description='AST-based static code analyzer for .NET Core and WPF C# solutions.')
    parser.add_argument('target', nargs='?', default=default_path, help='Path to a .sln file or project directory.')
    parser.add_argument('-o', '--output', default='csharp_audit_report.html', help='Output report path.')
    parser.add_argument('--format', choices=['html', 'sarif', 'both'], default='html', help='Report output format.')
    parser.add_argument('--no-browser', action='store_true', help='Do not open browser window.')
    parser.add_argument(
        '--fail-on',
        type=lambda s: 'None' if s.lower() == 'none' else s.upper(),
        choices=['CRITICAL', 'ERROR', 'WARNING', 'INFO', 'None'],
        default='CRITICAL',
    )
    parser.add_argument(
        '--min-severity',
        type=str.upper,
        choices=['CRITICAL', 'ERROR', 'WARNING', 'INFO'],
        default='INFO',
    )
    parser.add_argument('--ignore-categories', default='', help='Comma-separated categories to exclude.')
    parser.add_argument('--ignore-rules', default='', help='Comma-separated rule IDs to exclude (e.g., "DN023,DN024").')
    parser.add_argument('--list-rules', action='store_true', help='Print all available rule IDs, severities, and categories, then exit.')
    parser.add_argument(
        '--git-diff',
        default=None,
        help='Only scan .cs files changed relative to a Git ref (e.g., HEAD, HEAD~1, origin/main...HEAD).',
    )

    # Quality Gate threshold flags
    qg = parser.add_argument_group('Quality Gate Thresholds')
    qg.add_argument('--max-debt-ratio', type=float, default=10.0, help='Max allowed technical debt ratio %% for Releasability (default: 10.0).')
    qg.add_argument('--max-hotspots', type=int, default=5, help='Max allowed Security Review hotspots for Releasability (default: 5).')
    qg.add_argument(
        '--min-reliability-grade',
        type=str.upper,
        choices=['A', 'B', 'C', 'D', 'E'],
        default='B',
        help='Minimum Reliability grade to pass Quality Gate (default: B).',
    )
    qg.add_argument(
        '--min-security-grade',
        type=str.upper,
        choices=['A', 'B', 'C', 'D', 'E'],
        default='A',
        help='Minimum Security Vulnerabilities grade to pass Quality Gate (default: A).',
    )
    qg.add_argument('--allow-critical', action='store_true', help='Allow CRITICAL issues without automatically failing Releasability.')
    qg.add_argument(
        '--fail-on-grade',
        type=lambda s: 'None' if s.lower() == 'none' else s.upper(),
        choices=['A', 'B', 'C', 'D', 'E', 'None'],
        default='None',
        help='Exit with code 1 if any health factor receives this grade or worse.',
    )
    return parser.parse_args()

if __name__ == '__main__':
    args = parse_args()
    if args.list_rules:
        print_rules_table()
        sys.exit(0)
    ignore_cat_list = [c.strip() for c in args.ignore_categories.split(',') if c.strip()]
    ignore_rule_list = [r.strip() for r in args.ignore_rules.split(',') if r.strip()]
    sys.exit(scan_csharp_solution(
        args.target,
        output_path=args.output,
        report_format=args.format,
        open_browser=not args.no_browser,
        fail_on=args.fail_on,
        min_severity=args.min_severity,
        ignore_categories=ignore_cat_list,
        ignore_rules=ignore_rule_list,
        max_debt_ratio=args.max_debt_ratio,
        max_hotspots=args.max_hotspots,
        min_reliability_grade=args.min_reliability_grade,
        min_security_grade=args.min_security_grade,
        allow_critical=args.allow_critical,
        fail_on_grade=args.fail_on_grade,     
        git_diff_ref=args.git_diff,
    ))

# --- END OF CHUNK 8D ---
