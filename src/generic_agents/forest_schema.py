"""Small serializable field definitions for the forestry extension."""
import re


def field(key, label, kind='text', *, choices=(), required=True, minimum=None, maximum=None, hint=''):
    if not re.fullmatch('[a-z][a-z0-9_]{0,49}', key) or key in ('constructor', 'prototype'):
        raise ValueError(f'Invalid field name: {key}')
    if kind not in ('text', 'date', 'datetime', 'number', 'select'):
        raise ValueError(f'Invalid field kind: {kind}')
    if bool(choices) != (kind == 'select') or len(choices) != len(set(choices)):
        raise ValueError(f'Invalid choices: {key}')
    return dict(key=key, label=label, kind=kind, choices=list(choices), required=required,
                minimum=None if minimum is None else str(minimum),
                maximum=None if maximum is None else str(maximum), hint=hint)


def step(name, role, purpose, output, *fields):
    agent = role if role in ('业务智能体', '数据管理智能体', '多模感知智能体') else '人工确认'
    return dict(name=name, role=role if agent == '人工确认' else '', agent=agent,
                purpose=purpose, output=output, fields=list(fields))


def scene(name, trigger, output, *steps):
    keys = [f['key'] for node in steps for f in node['fields']]
    if len(set(keys)) != len(keys) or not steps or steps[-1]['agent'] != '人工确认':
        raise ValueError(f'Check fields and reviewer: {name}')
    return dict(name=name, trigger=trigger, output=output, steps=list(steps))
