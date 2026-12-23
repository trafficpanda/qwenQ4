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
    """Escape literal controls in strings without changing existing escapes."""
    out = []
    in_string = escape = False
    for char in text:
        if in_string and ord(char) < 0x20:
            out.append(json.dumps(char)[1:-1])
            escape = False
            continue
        out.append(char)
        if in_string:
            if escape:
                escape = False
            elif char == chr(92):
                escape = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
    return ''.join(out)


def try_repair_json(raw):
    """Repair formatting only; never complete an unfinished argument value."""
    try:
        return parse_tool_arguments(raw)
    except (ValueError, TypeError, RecursionError):
        pass
    if not isinstance(raw, str) or len(raw) > 1_000_000:
        return None
    text = _escape_control_chars(raw.rstrip())
    if not text.startswith('{'):
        return None
    try:
        return parse_tool_arguments(text)
    except (ValueError, TypeError, RecursionError):
        pass
    scanned = _scan_json(text)
    if scanned is None:
        return None
    stack, in_string, escape = scanned
    # A missing quote, primitive or key may hide arbitrary missing content.
    # Closing containers is safe only after an already closed string/container.
    if in_string or escape or not stack or text[-1:] not in ('"', '}', ']'):
        return None
    try:
        return parse_tool_arguments(text + _close_containers(stack))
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
    def bound_strings(item):
        if item.get('type') == 'string':
            item['maxLength'] = min(item.get('maxLength', 1500), 1500)
        for child in item.get('properties', {}).values():
            bound_strings(child)
        if isinstance(item.get('items'), dict):
            bound_strings(item['items'])
    bound_strings(schema)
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
