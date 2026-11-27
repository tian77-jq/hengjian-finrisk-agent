"""Declared output contracts, independent of execution and publication."""
from collections.abc import Mapping

POLICIES = ('opaque', 'status', 'blocked', 'suitability', 'wealth', 'scan')
STATUS = {'ok': 'satisfied', 'partial': 'partial', 'needs_info': 'needs_info',
          'blocked': 'blocked', 'failed': 'failed', 'empty': 'needs_info',
          'unavailable': 'needs_info'}


def business_status(policy, output):
    if policy == 'opaque':
        return 'not_evaluated'
    if not isinstance(output, Mapping):
        raise ValueError('技能输出不符合已声明的对象契约')
    if policy == 'status':
        if output.get('status') not in STATUS:
            raise ValueError('技能输出缺少已登记的status')
        return STATUS[output['status']]
    if policy == 'blocked':
        if type(output.get('blocked')) is not bool:
            raise ValueError('技能输出缺少blocked布尔值')
        return 'blocked' if output['blocked'] else 'satisfied'
    if policy in ('suitability', 'wealth'):
        states = ({'matched': 'satisfied', 'mismatch': 'blocked', 'insufficient': 'needs_info'}
                  if policy == 'suitability' else
                  {'passed': 'satisfied', 'blocked': 'blocked', 'needs_info': 'needs_info'})
        if output.get('verdict') not in states:
            raise ValueError('技能输出的verdict不在已声明的契约内')
        return states[output['verdict']]
    if policy == 'scan':
        n = output.get('scanned')
        if type(n) is not int or n < 0:
            raise ValueError('扫描结果缺少有效scanned计数')
        return 'satisfied' if n else 'needs_info'
    raise ValueError('未登记的技能输出策略')


def aggregate(states):
    for status in ('failed', 'blocked', 'needs_info', 'partial', 'not_evaluated'):
        if status in states:
            return status
    return 'satisfied' if states else 'not_evaluated'
