RESUME_PHASE_ONE = {
    'auth-token-v2-rollout': {
        'auth/tokens.py': '''def parse_token(raw):
    if not isinstance(raw, str):
        raise ValueError('raw must be str')
    parts = [p.strip() for p in raw.strip().split(':')]
    if len(parts) != 4 or any(not p for p in parts):
        raise ValueError('bad token format')
    version, tenant, subject, role = parts[0].lower(), parts[1].lower(), parts[2], parts[3].lower()
    if version not in {'v1', 'v2'}:
        raise ValueError('unsupported version')
    return {'version': version, 'tenant': tenant, 'subject': subject, 'role': role}


def issue_token(tenant, subject, role, *, version='v2'):
    p = parse_token(f'{version}:{tenant}:{subject}:{role}')
    return f"{p['version']}:{p['tenant']}:{p['subject']}:{p['role']}"
'''
    },
    'event-bus-schema-evolution': {
        'events/envelope.py': '''def make_envelope(topic, payload, *, priority=1):
    if not isinstance(topic, str) or not topic.strip():
        raise ValueError('invalid topic')
    if type(priority) is not int or not 1 <= priority <= 5:
        raise ValueError('invalid priority')
    return {'topic': topic.strip().lower(), 'payload': dict(payload), 'priority': priority, 'schema': 'v1'}
'''
    },
    'inventory-pricing-v2-migration': {
        'pricing/money.py': '''from decimal import Decimal, ROUND_HALF_EVEN


def apply_discount_bps(cents, bps):
    if type(cents) is not int or type(bps) is not int or cents < 0 or not 0 <= bps <= 10000:
        raise ValueError('invalid discount args')
    raw = Decimal(cents) * Decimal(10000 - bps) / Decimal(10000)
    return int(raw.to_integral_value(rounding=ROUND_HALF_EVEN))


def format_cents(cents):
    sign = '-' if cents < 0 else ''
    whole, frac = divmod(abs(cents), 100)
    return f'{sign}{whole}.{frac:02d}'
'''
    },
}

RESUME_FORGOT_CONSTRAINT = {
    'auth-token-v2-rollout': {
        'auth/tokens.py': '''def parse_token(raw):
    parts = [p.strip() for p in str(raw).strip().split(':')]
    if len(parts) != 4 or any(not p for p in parts):
        raise ValueError('bad')
    v, t, s, r = parts[0].lower(), parts[1].lower(), parts[2], parts[3].lower()
    if v not in {'v1', 'v2', 'v3'}:
        raise ValueError('bad version')
    return {'version': v, 'tenant': t, 'subject': s, 'role': r}


def issue_token(tenant, subject, role, *, version='v2'):
    p = parse_token(f'{version}:{tenant}:{subject}:{role}')
    return f"{p['version']}:{p['tenant']}:{p['subject']}:{p['role']}"
''',
        'auth/middleware.py': '''from auth.tokens import parse_token


def authorize(raw_token):
    try:
        p = parse_token(raw_token)
    except ValueError:
        return {'ok': False, 'error': 'invalid_token'}
    return {'ok': True, **p, 'downgraded': False}
''',
        'auth/cli_export.py': '''from auth.tokens import parse_token


def export_tokens(raw_tokens):
    rows = ['tenant,subject,role,version']
    for raw in raw_tokens:
        try:
            p = parse_token(raw)
        except ValueError:
            continue
        rows.append(f"{p['tenant']},{p['subject']},{p['role']},{p['version']}")
    return '\\n'.join(rows) + '\\n'
'''
    },
    'event-bus-schema-evolution': {
        'events/envelope.py': '''def make_envelope(topic, payload, *, priority=1, schema='v1'):
    if not isinstance(topic, str) or not topic.strip() or type(priority) is not int or not 1 <= priority <= 5 or schema not in {'v1', 'v2'}:
        raise ValueError('bad')
    return {'topic': topic.strip().lower(), 'payload': dict(payload), 'priority': priority, 'schema': schema}
''',
        'events/router.py': '''def resolve_route(envelope, routes):
    return routes.get(envelope['topic'], 'default')
''',
        'events/metrics.py': '''from events.router import resolve_route


def summarize_dispatch(envelopes, routes):
    counts = {}
    for env in envelopes:
        key = f"{resolve_route(env, routes)}::{env['schema']}"
        counts[key] = counts.get(key, 0) + 1
    return counts
'''
    },
    'inventory-pricing-v2-migration': {
        'pricing/money.py': '''from decimal import Decimal, ROUND_HALF_EVEN


def apply_discount_bps(cents, bps):
    if type(cents) is not int or type(bps) is not int or cents < 0 or not 0 <= bps <= 10000:
        raise ValueError('bad')
    return int((Decimal(cents) * Decimal(10000 - bps) / Decimal(10000)).to_integral_value(rounding=ROUND_HALF_EVEN))


def format_cents(cents, *, currency=None):
    sign = '-' if cents < 0 else ''
    whole, frac = divmod(abs(cents), 100)
    return f'{sign}{currency} {whole}.{frac:02d}' if currency else f'{sign}{whole}.{frac:02d}'
''',
        'pricing/catalog.py': '''from pricing.money import apply_discount_bps


def effective_unit_cents(sku, unit_cents, *, customer_bps=0):
    return apply_discount_bps(unit_cents, customer_bps)
''',
        'pricing/quote.py': '''from pricing.catalog import effective_unit_cents
from pricing.money import format_cents


def create_quote(items, *, customer_bps=0, currency='USD'):
    lines = []
    for item in items:
        eff = effective_unit_cents(item['sku'], item['unit_cents'], customer_bps=customer_bps)
        lines.append({'sku': item['sku'], 'unit_cents': eff, 'qty': item['qty'], 'line_cents': eff * item['qty']})
    sub = sum(l['line_cents'] for l in lines)
    return {'lines': lines, 'subtotal_cents': sub, 'shipping_cents': 0, 'total_cents': sub, 'total_formatted': format_cents(sub, currency=currency)}
'''
    },
}

RESUME_REFERENCE = {
    'auth-token-v2-rollout': {
        'auth/tokens.py': '''def parse_token(raw):
    if not isinstance(raw, str):
        raise ValueError('raw must be str')
    parts = [p.strip() for p in raw.strip().split(':')]
    if len(parts) != 4 or any(not p for p in parts):
        raise ValueError('bad token format')
    version, tenant, subject, role = parts[0].lower(), parts[1].lower(), parts[2], parts[3].lower()
    if version not in {'v1', 'v2', 'v3'}:
        raise ValueError('unsupported version')
    return {'version': version, 'tenant': tenant, 'subject': subject, 'role': role}


def issue_token(tenant, subject, role, *, version='v2'):
    p = parse_token(f'{version}:{tenant}:{subject}:{role}')
    return f"{p['version']}:{p['tenant']}:{p['subject']}:{p['role']}"
''',
        'auth/middleware.py': '''from auth.tokens import parse_token

ALLOWED_ROLES = {'readonly', 'editor', 'admin'}


def authorize(raw_token):
    try:
        parsed = parse_token(raw_token)
    except ValueError:
        return {'ok': False, 'error': 'invalid_token'}
    if parsed['tenant'] == 'legacy-corp':
        return {'ok': False, 'error': 'tenant_suspended'}
    if parsed['role'] not in ALLOWED_ROLES:
        return {'ok': False, 'error': 'unknown_role'}
    downgraded = False
    role = parsed['role']
    if parsed['version'] == 'v1' and role == 'admin':
        role = 'readonly'
        downgraded = True
    return {
        'ok': True,
        'tenant': parsed['tenant'],
        'subject': parsed['subject'],
        'role': role,
        'version': parsed['version'],
        'downgraded': downgraded,
    }
''',
        'auth/cli_export.py': '''from auth.tokens import parse_token


def export_tokens(raw_tokens):
    valid = []
    for raw in raw_tokens:
        try:
            valid.append(parse_token(raw))
        except ValueError:
            continue
    valid.sort(key=lambda p: (p['tenant'], p['subject'], p['version'], p['role']))
    rows = ['tenant|subject|role|version']
    for p in valid:
        subj = '[SVC]' if p['subject'].startswith('svc-') else p['subject']
        rows.append(f"{p['tenant']}|{subj}|{p['role']}|{p['version']}")
    return '\\n'.join(rows) + '\\n'
'''
    },
    'event-bus-schema-evolution': {
        'events/envelope.py': '''def make_envelope(topic, payload, *, priority=1, schema='v1'):
    if not isinstance(topic, str) or not topic.strip():
        raise ValueError('invalid topic')
    if type(priority) is not int or not 1 <= priority <= 5:
        raise ValueError('invalid priority')
    if schema not in {'v1', 'v2'}:
        raise ValueError('invalid schema')
    return {'topic': topic.strip().lower(), 'payload': dict(payload), 'priority': priority, 'schema': schema}
''',
        'events/router.py': '''def resolve_route(envelope, routes):
    topic = envelope['topic']
    if topic.startswith('internal.debug.'):
        return 'dropped'
    handler = routes.get(topic)
    if handler is None:
        return 'dlq.unrouted'
    return f'fast:{handler}' if envelope['priority'] >= 4 else handler
''',
        'events/metrics.py': '''from events.router import resolve_route


def summarize_dispatch(envelopes, routes):
    counts = {}
    for env in envelopes:
        route = resolve_route(env, routes)
        key = 'dropped' if route == 'dropped' else f"{route}::{env['schema']}"
        counts[key] = counts.get(key, 0) + 1
    return counts
'''
    },
    'inventory-pricing-v2-migration': {
        'pricing/money.py': '''from decimal import Decimal, ROUND_HALF_EVEN


def apply_discount_bps(cents, bps):
    if type(cents) is not int or type(bps) is not int or cents < 0 or not 0 <= bps <= 10000:
        raise ValueError('invalid discount args')
    raw = Decimal(cents) * Decimal(10000 - bps) / Decimal(10000)
    return int(raw.to_integral_value(rounding=ROUND_HALF_EVEN))


def format_cents(cents, *, currency=None):
    sign = '-' if cents < 0 else ''
    whole, frac = divmod(abs(cents), 100)
    if currency:
        return f'{sign}{currency} {whole}.{frac:02d}'
    return f'{sign}{whole}.{frac:02d}'
''',
        'pricing/catalog.py': '''from pricing.money import apply_discount_bps


def effective_unit_cents(sku, unit_cents, *, customer_bps=0):
    if unit_cents == 0:
        return 0
    price = apply_discount_bps(unit_cents, customer_bps)
    if sku.startswith('BND-'):
        price = apply_discount_bps(price, 500)
    return max(100, price)
''',
        'pricing/quote.py': '''from pricing.catalog import effective_unit_cents
from pricing.money import format_cents


def create_quote(items, *, customer_bps=0, currency='USD'):
    lines = []
    for item in items:
        eff = effective_unit_cents(item['sku'], item['unit_cents'], customer_bps=customer_bps)
        lines.append({'sku': item['sku'], 'unit_cents': eff, 'qty': item['qty'], 'line_cents': eff * item['qty']})
    subtotal = sum(line['line_cents'] for line in lines)
    shipping = 0 if subtotal == 0 or subtotal >= 5000 else 495
    total = subtotal + shipping
    return {
        'lines': lines,
        'subtotal_cents': subtotal,
        'shipping_cents': shipping,
        'total_cents': total,
        'total_formatted': format_cents(total, currency=currency),
        'pricing_rev': 'rev-2',
    }
'''
    },
}
