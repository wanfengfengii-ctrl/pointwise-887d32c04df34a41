import json

from desk.requests import DeskRequestStore
from release.freeze import FrozenRevisionStore
from release.installations import InstallationLedger
from storage import Problem, canonical


class LeadQueue:
    schema = '''
        CREATE TABLE IF NOT EXISTS lead_positions (
            session TEXT NOT NULL,
            installation INTEGER NOT NULL,
            cue TEXT NOT NULL,
            cursor TEXT NOT NULL,
            PRIMARY KEY (session, installation, cue)
        )
    '''

    def __init__(self, db):
        self.db = db

    def location(self, session, cue):
        confirmed = InstallationLedger(self.db).get_confirmed(session)
        if confirmed is None:
            raise Problem(404, 'installation_not_confirmed')
        for entry in confirmed['entries']:
            if entry['cue'] == cue:
                return confirmed, entry['frozen']
        raise Problem(404, 'cue_not_installed')

    def _cursor(self, session, installation, cue):
        row = self.db.execute(
            'SELECT cursor FROM lead_positions WHERE session = ? AND installation = ? AND cue = ?',
            (session, installation, cue),
        ).fetchone()
        return None if row is None else json.loads(row['cursor'])

    def plan_correction(self, session, installation, cue, original, revision):
        cursor = self._cursor(session, installation, cue)
        issued = FrozenRevisionStore(self.db).get(original)
        seen = 0 if cursor is None else min(cursor['position'], len(issued.fragments))
        old_prefix = [(part.fragment, part.text) for part in issued.fragments[:seen]]
        new_prefix = [(part.fragment, part.text) for part in revision.fragments[:seen]]
        return {'seen': seen, 'decision': 'splice' if old_prefix == new_prefix else 'supplement'}

    def next_fragment(self, session, cue, operation):
        confirmed, initial = self.location(session, cue)
        installation = confirmed['installation']
        for pending in DeskRequestStore(self.db).list_pending(session):
            if pending.kind == 'correction' and pending.command['installation'] == installation:
                if pending.params['cue'] == cue:
                    raise Problem(409, 'correction_pending')
        cursor = self._cursor(session, installation, cue)
        if cursor is None:
            cursor = {'frozen': initial, 'position': 0, 'supplement': None}
        frozen = FrozenRevisionStore(self.db).get(cursor['frozen'])
        position = cursor['position']
        kind = 'fragment'
        if position < len(frozen.fragments):
            fragment = frozen.fragments[position].fragment
        elif position == len(frozen.fragments) and cursor['supplement'] is not None:
            fragment = cursor['supplement']['operation']
            kind = 'supplement'
        else:
            raise Problem(409, 'cue_finished')
        return {
            'session': session, 'operation': operation, 'cue': cue,
            'issue': confirmed['issue'], 'installation': installation,
            'frozen': frozen.frozen, 'generation': 0, 'position': position,
            'kind': kind, 'fragment': fragment,
        }

    def accept_display(self, outcome):
        display = outcome['display']
        session, installation, cue = display['session'], display['installation'], display['cue']
        prior = self._cursor(session, installation, cue)
        cursor = {
            'frozen': display['frozen'], 'position': outcome['position'],
            'supplement': None if prior is None else prior['supplement'],
        }
        self._accept(session, installation, cue, cursor)

    def accept_correction(self, outcome, plan):
        splice = plan['decision'] == 'splice'
        cursor = {
            'frozen': outcome['new_frozen'] if splice else outcome['original_frozen'],
            'position': outcome['position'],
            'supplement': None if splice else {'operation': outcome['operation'], 'text': outcome['text']},
        }
        self._accept(outcome['session'], outcome['installation'], outcome['cue'], cursor, correction=True)

    def _accept(self, session, installation, cue, cursor, *, correction=False):
        current = self._cursor(session, installation, cue)
        if current is not None:
            incoming, observed = cursor['position'], current['position']
            if incoming < observed or (incoming == observed and not correction):
                return
        self.db.execute(
            '''INSERT INTO lead_positions VALUES (?, ?, ?, ?)
               ON CONFLICT(session, installation, cue) DO UPDATE SET cursor = excluded.cursor''',
            (session, installation, cue, canonical(cursor)),
        )
