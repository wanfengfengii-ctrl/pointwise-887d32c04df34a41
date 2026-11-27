import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from storage import Problem
from tests.fixture import BoothTest


@contextmanager
def services():
    booth = BoothTest()
    try:
        booth.setUp()
        yield booth
    finally:
        booth.doCleanups()


def attempt_step(booth, operation):
    try:
        return booth.step(operation)
    except Problem as error:
        if error.status != 409 or error.code not in {'stale_display', 'cue_finished'}:
            raise
        return {'error': error.code}


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def row_view(row):
    return [row['sequence'], row['cue'], row['fragment'], row['text'], row['frozen']]


def handover(booth, *, allow_unfinished=False):
    displays = booth.snapshot()['displays']
    try:
        sealed = booth.post('/seal', operation='HAND')
    except Problem as error:
        if not allow_unfinished or (error.status, error.code) != (409, 'session_not_finished'):
            raise
        return {'displays': [row_view(row) for row in displays], 'closeout_error': error.code}
    booth.reopen()
    copy = booth.desk('/closeout', query={'number': sealed['number']})
    rows = sealed['ledger']['entries']
    return {
        'displays': [row_view(row) for row in displays],
        'ledger': [row_view(row) for row in rows],
        'origins': [row['origin']['frozen'] for row in rows],
        'supplement_target': next((row['origin']['corrected_frozen'] for row in rows
                                   if row['kind'] == 'supplement'), None),
        'sealed_replay': copy == sealed,
    }


def view(decision, displays, supplement_target=None, **others):
    return {
        'decision': decision[0], 'prefix': decision[1], 'displays': displays,
        'ledger': displays, 'origins': [row[4] for row in displays],
        'supplement_target': supplement_target, 'sealed_replay': True, **others,
    }


def display_first(booth, old, other, new):
    booth.step('N1')
    booth.controls.discard_reply('/present', 'N2')
    pending = booth.step('N2')
    audience = booth.screen('/audience', query={'session': booth.session})
    require(pending['status'] == 'pending' and audience['operation'] == 'N2'
            and audience['text'] == '左转', 'old B was not observed after the discarded response')
    booth.controls.discard_reply('/correct', 'E')
    require(booth.correct(new)['status'] == 'pending', 'correction reply was not discarded')
    booth.reopen()
    decision = booth.status('E')
    replay = booth.step('N2')
    same = booth.correct(new) == decision
    booth.step('N3')
    attempt_step(booth, 'N4')
    booth.step('K1', 'K')
    booth.step('K2', 'K')
    actual = {
        'decision': decision['decision'], 'prefix': decision['prefix_sequences'],
        'old_receipt': [replay['first']['sequence'], replay['display']['text']],
        'same_correction': same, **handover(booth),
    }
    prefix = [[1, 'C', 'A', '请', old], [2, 'C', 'B', '左转', old]]
    expected = view(('supplement', [1, 2]), prefix + [
        [3, 'C', 'C', '进厅', old], [4, 'C', 'E', booth.notice, old],
        [5, 'K', 'F', '灯光', other], [6, 'K', 'G', '放映', other],
    ], new, old_receipt=[2, '左转'], same_correction=True)
    known_fault = actual['decision'] == 'splice' and actual['displays'][2] == [3, 'C', 'D', '到蓝厅', new]
    return expected, actual, known_fault


def deliver_with_old_parked(booth, new):
    booth.step('N1')
    arrived, resume = booth.controls.pause_request('/present', 'OLD')
    with ThreadPoolExecutor(max_workers=1) as worker:
        delayed = worker.submit(attempt_step, booth, 'OLD')
        try:
            require(arrived.wait(4), 'old B did not reach the parked HTTP request')
            booth.controls.discard_reply('/correct', 'E')
            require(booth.correct(new)['status'] == 'pending', 'correction reply was not discarded')
            evidence = booth.screen('/receipt', query={'session': booth.session, 'operation': 'E'})
            require(evidence['outcome']['status'] == 'applied', 'correction did not commit before releasing old B')
            independent = booth.step('K1', 'K')
        finally:
            resume.set()
        delayed.result(timeout=10)
    booth.reopen()
    return independent['display']['text']


def correction_first(booth, old, other, new):
    independent = deliver_with_old_parked(booth, new)
    decision = booth.status('E')
    late = booth.status('OLD')
    same = booth.correct(new) == decision
    booth.step('N2')
    attempt_step(booth, 'N3')
    booth.step('K2', 'K')
    actual = {
        'decision': decision['decision'], 'prefix': decision['prefix_sequences'],
        'late': [late['status'], late.get('error')], 'same_correction': same,
        'other_during_pending': independent, **handover(booth),
    }
    expected = view(('splice', [1]), [
        [1, 'C', 'A', '请', old], [2, 'K', 'F', '灯光', other], [3, 'C', 'B', '右转', new],
        [4, 'C', 'D', '到蓝厅', new], [5, 'K', 'G', '放映', other],
    ], late=['rejected', 'stale_display'], same_correction=True, other_during_pending='灯光')
    known_fault = actual['late'][0] == 'applied' and actual['displays'][2] == [3, 'C', 'B', '左转', old]
    return expected, actual, known_fault


def supplement_first(booth, old, other, new):
    independent = deliver_with_old_parked(booth, new)
    decision = booth.status('E')
    late = booth.status('OLD')
    same = booth.correct(new) == decision
    for operation in ('N2', 'N3', 'N4'):
        attempt_step(booth, operation)
    booth.step('K2', 'K')
    actual = {
        'decision': decision['decision'], 'prefix': decision['prefix_sequences'],
        'same_correction': same, 'other_during_pending': independent,
        **handover(booth, allow_unfinished=True),
    }
    expected = view(('supplement', [1]), [
        [1, 'C', 'A', '请', old], [2, 'K', 'F', '灯光', other], [3, 'C', 'B', '左转', old],
        [4, 'C', 'C', '进厅', old], [5, 'C', 'E', booth.notice, old], [6, 'K', 'G', '放映', other],
    ], new, same_correction=True, other_during_pending='灯光')
    known_fault = (late['status'] == 'applied' and actual.get('closeout_error') == 'session_not_finished'
                   and not any(row[2] == 'E' for row in actual['displays']))
    return expected, actual, known_fault


def main():
    cases = {
        'display-first': (display_first, 'R1'), 'correction-first': (correction_first, 'R1'),
        'supplement-first': (supplement_first, 'R2'),
    }
    parser = argparse.ArgumentParser(description='Replay the two caption correction orders')
    parser.add_argument('--case', choices=('all', *cases), default='all')
    selected = parser.parse_args().case
    business_fault = False
    inconclusive = False
    for name, (run, revision) in cases.items():
        if selected not in ('all', name):
            continue
        try:
            with services() as booth:
                origins = booth.prepare()
                target = booth.freeze(revision)
                expected, actual, known_fault = run(booth, origins['C'], origins['K'], target)
        except Exception as error:
            print(f'INCIDENT_EXECUTION_ERROR {name}: {type(error).__name__}: {error}')
            inconclusive = True
            continue
        print(json.dumps({'case': name, 'expected': expected, 'actual': actual}, ensure_ascii=False))
        if actual != expected:
            if known_fault:
                print(f'CAPTION_CORRECTION_SPLICE {name}')
                business_fault = True
            else:
                print(f'INCIDENT_OTHER_DIFFERENCE {name}')
                inconclusive = True
    if inconclusive:
        return 2
    return int(business_fault)


if __name__ == '__main__':
    raise SystemExit(main())
