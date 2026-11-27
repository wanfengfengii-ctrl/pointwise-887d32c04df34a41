from dataclasses import replace

from draft.text import validate_text
from release.freeze import FrozenRevision
from screen.history import ScreenHistory
from screen.install import read_installed_program
from screen.playback import PlaybackStore
from screen.receipts import ScreenReceiptStore
from storage import Problem, identifier


def decide_correction(prefix, revision):
    """以屏端实显历史为准，按实显顺序逐位核对片标识和文字。"""
    seen = len(prefix)
    decision = 'splice'
    for index, displayed in enumerate(prefix):
        if index >= len(revision.fragments):
            seen = index
            decision = 'supplement'
            break
        target = revision.fragments[index]
        if (displayed.fragment, displayed.text) != (target.fragment, target.text):
            seen = index + 1
            decision = 'supplement'
            break
    return {'seen': seen, 'decision': decision}


def record_correction(db, data):
    command = {key: identifier(data.get(key)) for key in ('session', 'cue', 'operation', 'issue')}
    text = validate_text(data.get('text'))
    installation = data.get('installation')
    if type(installation) is not int or installation < 1:
        raise Problem(400, 'invalid_installation')
    revision = FrozenRevision.from_dict(data.get('revision'))
    command.update(installation=installation, text=text, revision=revision.to_dict())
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
    plan = decide_correction(prefix, revision)
    if plan['decision'] == 'splice':
        updated = replace(
            playback, revision=revision, correction=operation,
            generation=playback.generation + 1,
        )
    else:
        updated = replace(
            playback, correction=operation, generation=playback.generation + 1,
            supplement={'operation': operation, 'text': text},
        )
    store.save(installed, cue, updated)
    return receipts.record('correction', command, details={
        'decision': plan['decision'], 'cue': cue, 'issue': command['issue'],
        'installation': installation, 'original_frozen': playback.revision.frozen,
        'new_frozen': revision.frozen, 'text': text, 'position': updated.position,
        'prefix_sequences': [row.sequence for row in prefix[:plan['seen']]],
    })
