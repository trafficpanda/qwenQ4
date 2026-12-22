"""Parse tool arguments without guessing missing commands or file contents."""
import json


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key: ' + key)
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError('Invalid JSON constant: ' + value)


def parse_tool_arguments(raw):
    if not isinstance(raw, str) or len(raw) > 1_000_000:
        raise ValueError('Tool arguments must be a JSON object string below 1 MB')
    result = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    if not isinstance(result, dict):
        raise ValueError('Tool arguments must be a JSON object')
    return result


def _scan_json(text):
    """Scan JSON tracking containers and string state.

    Returns (stack, in_string, escape) after consuming the entire input.
    """
    stack = []
    in_string = False
    escape = False
    for char in text:
        if in_string:
            if escape:
                escape = False
            elif char == '\\':
                escape = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in '{[':
            stack.append(char)
        elif char in '}]':
            if not stack or stack.pop() != ('{' if char == '}' else '['):
                return None  # mismatched bracket
    return stack, in_string, escape


def _close_containers(stack):
    """Build the closing suffix for a container stack."""
    return ''.join('}' if char == '{' else ']' for char in reversed(stack))


def _escape_control_chars(text):
    """Escape raw control characters (0x00-0x1F) inside JSON string values."""
    out = []
    in_string = False
    esc = False
    for ch in text:
        if in_string:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                in_string = False
                out.append(ch)
            elif ord(ch) < 0x20:
                out.append('\\' + ch if ch in '\\nrt' else '\\u%04x' % ord(ch))
            else:
                out.append(ch)
        else:
            if ch == '"':
                in_string = True
            out.append(ch)
    return ''.join(out)


def try_repair_json(raw):
    """Restore truncated JSON from model tool-call output.

    Handles two classes of truncation:

    1. **Closed containers** – the text ends cleanly after a quoted string or
       bracket but outer ``}`` / ``]`` are missing.
    2. **Unterminated strings** – the text ends *inside* a JSON string (the
       model hit its token limit mid-value).  We close the dangling quote and
       then every open container, yielding a valid object whose last value is
       simply truncated.  The caller's schema validation still runs.

    Never shortens a command, discards a key, or guesses a primitive value:
    all such cases require a fresh model generation.
    """
    try:
        return parse_tool_arguments(raw)
    except (ValueError, TypeError, RecursionError):
        pass
    if not isinstance(raw, str) or len(raw) > 1_000_000:
        return None
    text = raw.rstrip()
    if not text.startswith('{'):
        return None
    scanned = _scan_json(text)
    if scanned is None:
        return None
    stack, in_string, escape = scanned
    # Nothing to close and no open string – already valid (but failed parse,
    # e.g. duplicate key or non-object root).  No point retrying.
    if not stack and not in_string:
        return None
    candidate = text
    if in_string:
        # Trailing backslash means the escape sequence itself is incomplete;
        # drop it so we don't emit a dangling ``\\"`` that eats the closing
        # quote.
        if escape:
            candidate = candidate[:-1]
        candidate += '"'
    candidate += _close_containers(stack)
    # Raw control characters inside strings (newlines in shell commands,
    # heredocs, multi-line content) are invalid per RFC 8259 strict mode.
    # Escape them so json.loads accepts the repaired candidate.
    candidate = _escape_control_chars(candidate)
    try:
        return parse_tool_arguments(candidate)
    except (ValueError, TypeError, RecursionError):
        return None


def validate_arguments(value, schema, path='arguments'):
    """Validate the subset used by the local tool catalog before any execution."""
    kind = schema.get('type')
    matches = {'object': isinstance(value, dict), 'array': isinstance(value, list),
               'string': isinstance(value, str), 'boolean': isinstance(value, bool),
               'integer': isinstance(value, int) and not isinstance(value, bool),
               'number': isinstance(value, (int, float)) and not isinstance(value, bool)}
    if kind in matches and not matches[kind]:
        raise ValueError(f'{path}: expected {kind}')
    if 'enum' in schema and value not in schema['enum']:
        raise ValueError(f'{path}: unsupported value')
    if isinstance(value, dict):
        properties = schema.get('properties')
        for name in schema.get('required', []):
            if name not in value:
                raise ValueError(f'{path}: missing required field {name}')
        if properties is not None:
            for name, item in value.items():
                if name not in properties:
                    raise ValueError(f'{path}: unknown field {name}')
                validate_arguments(item, properties[name], path + '.' + name)
    if isinstance(value, list):
        for item in value:
            validate_arguments(item, schema.get('items', {}), path + '[]')
    if isinstance(value, str) and len(value) > schema.get('maxLength', len(value)):
        raise ValueError(f'{path}: string exceeds maxLength')


ACTION_REQUIRED = {
    ('files', 'write'): ('path', 'content'), ('files', 'append'): ('path', 'content'),
    ('files', 'export'): ('path',), ('computer', 'applescript'): ('script',),
    ('browser', 'open'): ('url',), ('browser', 'fill'): ('selector', 'text'),
    ('browser', 'click'): ('selector',), ('browser', 'download'): ('selector',),
    ('browser', 'press'): ('key',), ('browser', 'evaluate'): ('script',),
}


def validate_tool_call(call, schemas):
    if not isinstance(call, dict) or not isinstance(call.get('function'), dict):
        raise ValueError('Malformed tool call')
    function = call['function']
    definition = next((s['function'] for s in schemas if s['function']['name'] == function.get('name')), None)
    if not definition:
        raise ValueError('Tool is not enabled for this request')
    raw = function.get('arguments', '')
    parsed = try_repair_json(raw)
    if parsed is None:
        raise ValueError('Incomplete or invalid JSON arguments')
    validate_arguments(parsed, definition['parameters'])
    for key in ACTION_REQUIRED.get((function['name'], parsed.get('action')), ()):
        if key not in parsed:
            raise ValueError('Missing field for this action: ' + key)
    if function['name'] in ('shell', 'ssh') and not parsed['command'].strip():
        raise ValueError('Empty command')
    function['arguments'] = json.dumps(parsed, ensure_ascii=False)
    return parsed


def recovery_argument_schema(function):
    schema = json.loads(json.dumps(function['parameters']))
    schema['additionalProperties'] = False
    actions = schema.get('properties', {}).get('action', {}).get('enum')
    if not actions:
        return schema
    variants = []
    for action in actions:
        variant = json.loads(json.dumps(schema))
        variant['properties']['action']['enum'] = [action]
        variant['required'] = sorted(set(variant.get('required', [])) | set(ACTION_REQUIRED.get((function['name'], action), ())))
        variants.append(variant)
    return {'oneOf': variants}
