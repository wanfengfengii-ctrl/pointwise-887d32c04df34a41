from dataclasses import replace

from draft.text import validate_text
from release.freeze import FrozenRevision
from screen.history import ScreenHistory
from screen.install import read_installed_program
from screen.playback import PlaybackStore
from screen.receipts import ScreenReceiptStore
from storage import Problem, identifier


def parse_plan(plan):
    if not isinstance(plan, dict) or plan.keys() != {'seen', 'decision'}:
        raise Problem(400, 'invalid_correction_plan')
    if type(plan['seen']) is not int or plan['seen'] < 0 or plan['decision'] not in ('splice', 'supplement'):
        raise Problem(400, 'invalid_correction_plan')
    return plan


def default_plan(original, revision):
    old_first, new_first = original.fragments[0], revision.fragments[0]
    same = (old_first.fragment, old_first.text) == (new_first.fragment, new_first.text)
    return {'seen': 1, 'decision': 'splice' if same else 'supplement'}


def record_correction(db, data):
    command = {key: identifier(data.get(key)) for key in ('session', 'cue', 'operation', 'issue')}
    text = validate_text(data.get('text'))
    installation = data.get('installation')
    if type(installation) is not int or installation < 1:
        raise Problem(400, 'invalid_installation')
    revision = FrozenRevision.from_dict(data.get('revision'))
    command.update(installation=installation, text=text, revision=revision.to_dict())
    if 'plan' in data:
        command['plan'] = parse_plan(data['plan'])
    session, cue, operation = command['session'], command['cue'], command['operation']
    receipts = ScreenReceiptStore(db)
    existing = receipts.get(session, operation)
    if existing is not None:
        return existing.check('correction', command)
    try:
        installed = read_installed_program(db, session)
        if not installed.matches(command['issue'], installation):
            raise Problem(409, 'stale_installation')
        if revision.cue != cue:
            raise Problem(409, 'wrong_revision_cue')
        store = PlaybackStore(db)
        playback = store.get(installed, cue)
        if playback.correction is not None:
            raise Problem(409, 'cue_already_corrected')
        prefix = ScreenHistory(db).read_cue_prefix(session, cue, installation)
        if not prefix:
            raise Problem(409, 'cue_not_started')
    except Problem as error:
        return receipts.record('correction', command, error=error.code)
    plan = command.get('plan')
    if plan is None:
        plan = default_plan(playback.revision, revision)
    if plan['decision'] == 'splice':
        updated = replace(playback, revision=revision, correction=operation)
    else:
        updated = replace(playback, correction=operation, supplement={'operation': operation, 'text': text})
    store.save(installed, cue, updated)
    return receipts.record('correction', command, details={
        'decision': plan['decision'], 'cue': cue, 'issue': command['issue'],
        'installation': installation, 'original_frozen': playback.revision.frozen,
        'new_frozen': revision.frozen, 'text': text, 'position': updated.position,
        'prefix_sequences': [row.sequence for row in prefix[:plan['seen']]],
    })
