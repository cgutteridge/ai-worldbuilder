#!/usr/bin/env python3
"""Tests for issues and snags (task #120): synthetic stores and journals only."""
from __future__ import annotations

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

import issue_log as L

FEATURE = L.parse_element('feature:q001_jubilee')
GROUND = L.parse_element('ground:48,-44')


class _Root(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / 'registry').mkdir()
        self.pic = self.root / 'shot.png'
        self.pic.write_bytes(b'png')

    def tearDown(self):
        self._tmp.cleanup()

    def snag(self, issue_id=None, title='Ground reads plaza as lawn', words='grass everywhere, this is a brick plaza',
             elements=None, **kw):
        kw.setdefault('source', 'user')
        kw.setdefault('confidence', 'confirmed')
        if kw['source'] == 'user':
            kw.setdefault('image', str(self.pic))
        return L.add_snag(self.root, issue_id=issue_id, new_title=None if issue_id else title,
                          words=words, elements=elements or [GROUND], **kw)

    def land_and_confirm(self, issue_id, snag_id='S-001'):
        """Fix an issue on ground 48,-44, journal a redesign, sync, and confirm it."""
        L.log_fix(self.root, issue_id, summary='fix', merged_at='2026-10-26T10:00:00Z', checks={snag_id: 'looks right'})
        self.journal(*build(1, '2026-10-26T09:00:00Z', 'ground', 'g1', [48, -44], 'aaa'),
                     *build(3, '2026-10-26T11:00:00Z', 'ground', 'g2', [48, -44], 'bbb'))
        L.sync(self.root)
        L.verdict(self.root, issue_id, all_fixed=True)

    def journal(self, *lines):
        (self.root / 'registry' / 'journal.jsonl').write_text('\n'.join(json.dumps(x) for x in lines) + '\n')


def undo(seq, ts, targets, status='landed'):
    return [{'op': 'begin', 'seq': seq, 'kind': 'undo', 'plan': 'undo:x', 'pass': 'ground', 'cell': [48, -44],
             'blob': 'u', 'ts': ts, 'targets': targets}, {'op': 'finish', 'seq': seq + 1, 'ref': seq, 'status': status}]


def build(seq, ts, pass_, plan, cell, blob, status='landed'):
    return [{'op': 'begin', 'seq': seq, 'kind': 'build', 'plan': plan, 'pass': pass_, 'cell': cell,
             'blob': blob, 'ts': ts}, {'op': 'finish', 'seq': seq + 1, 'ref': seq, 'status': status}]


class IntakeTest(_Root):
    def test_new_issue_holds_the_snag_and_copies_the_picture(self):
        issue, snag = self.snag()
        self.assertEqual(issue['id'], 'I-001')
        self.assertEqual(snag['id'], 'S-001')
        self.assertTrue((self.root / 'registry' / snag['image']).exists())
        self.assertEqual(L.verify(self.root), [])

    def test_user_snag_needs_a_picture_but_agent_snag_does_not(self):
        with self.assertRaises(L.IssueError):
            self.snag(image=None)
        issue, snag = self.snag(source='agent', confidence='suspected', words='ground stalled at 0% CPU')
        self.assertIsNone(snag['image'])

    def test_snag_needs_an_element(self):
        with self.assertRaises(L.IssueError):
            L.add_snag(self.root, issue_id=None, new_title='x', words='w', elements=[],
                       source='agent', confidence='suspected')

    def test_more_evidence_goes_on_the_existing_issue(self):
        issue, _ = self.snag()
        issue2, snag2 = self.snag(issue['id'], words='grey road not tarmac')
        self.assertEqual(issue2['id'], issue['id'])
        self.assertEqual(len(L.load(self.root)['issues']), 1)
        self.assertEqual(len(L.load(self.root)['issues'][0]['snags']), 2)

    def test_snag_on_a_confirmed_issue_reopens_it_as_a_regression(self):
        issue, _ = self.snag()
        self.land_and_confirm(issue['id'])
        _, snag = self.snag(issue['id'], words='lawn again')
        got = L.load(self.root)['issues'][0]
        self.assertEqual(got['status'], 'open')
        self.assertTrue(snag['regression'])


class FixLandedTest(_Root):
    def setUp(self):
        super().setUp()
        self.issue, _ = self.snag(elements=[GROUND, FEATURE])
        self.merged = '2026-10-26T10:00:00Z'

    def fix(self):
        L.log_fix(self.root, self.issue['id'], summary='fix', merged_at=self.merged,
                  checks={'S-001': 'plaza is brick'})

    def test_fix_without_check_lines_is_refused(self):
        with self.assertRaises(L.IssueError):
            L.log_fix(self.root, self.issue['id'], summary='fix', merged_at=self.merged, checks={})
        with self.assertRaises(L.IssueError):
            L.log_fix(self.root, self.issue['id'], summary='fix', merged_at=self.merged, checks={'S-001': ' '})

    def test_not_rebuilt_stays_open(self):
        self.journal(*build(1, '2026-10-26T09:00:00Z', 'ground', 'g1', [48, -44], 'aaa'))
        self.fix()
        self.assertEqual(L.sync(self.root), [])
        rep = L.rebuild_report(self.root, L.load(self.root)['issues'][0])
        self.assertEqual({st for _, st in rep['elements']}, {'not-rebuilt'})

    def test_rerun_with_identical_content_is_not_a_redesign(self):
        self.journal(*build(1, '2026-10-26T09:00:00Z', 'ground', 'g1', [48, -44], 'aaa'),
                     *build(3, '2026-10-26T11:00:00Z', 'ground', 'g2', [48, -44], 'aaa'))
        self.fix()
        rep = L.rebuild_report(self.root, L.load(self.root)['issues'][0])
        self.assertIn(('ground 48,-44', 'rerun-unchanged'), rep['elements'])

    def test_every_element_must_be_redesigned(self):
        self.journal(*build(1, '2026-10-26T09:00:00Z', 'ground', 'g1', [48, -44], 'aaa'),
                     *build(3, '2026-10-26T11:00:00Z', 'ground', 'g2', [48, -44], 'bbb'))
        self.fix()
        self.assertEqual(L.sync(self.root), [])          # feature not rebuilt yet
        self.journal(*build(1, '2026-10-26T09:00:00Z', 'ground', 'g1', [48, -44], 'aaa'),
                     *build(3, '2026-10-26T11:00:00Z', 'ground', 'g2', [48, -44], 'bbb'),
                     *build(5, '2026-10-26T11:30:00Z', 'feature', 'q001_jubilee', [48, -44], 'ccc'))
        self.assertEqual(L.sync(self.root), [self.issue['id']])
        self.assertEqual(L.load(self.root)['issues'][0]['status'], 'fix-landed')

    def test_mismatched_build_does_not_count(self):
        self.journal(*build(1, '2026-10-26T11:00:00Z', 'ground', 'g2', [48, -44], 'bbb', status='mismatched'))
        self.fix()
        rep = L.rebuild_report(self.root, L.load(self.root)['issues'][0])
        self.assertIn(('ground 48,-44', 'not-rebuilt'), rep['elements'])


class JournalReplayTest(_Root):
    def blobs(self, *lines):
        self.journal(*lines)
        return [b['seq'] for b in L.landed_builds(self.root)]

    def test_landed_undo_voids_its_targets(self):
        self.assertEqual(self.blobs(*build(1, 't1', 'ground', 'g', [48, -44], 'a'),
                                    *undo(3, 't2', [1])), [])

    def test_unlanded_undo_voids_nothing(self):
        self.assertEqual(self.blobs(*build(1, 't1', 'ground', 'g', [48, -44], 'a'),
                                    *undo(3, 't2', [1], status='mismatched')), [1])

    def test_abandoned_build_counts_for_nothing(self):
        self.assertEqual(self.blobs(*build(1, 't1', 'ground', 'g', [48, -44], 'a', status='abandoned')), [])

    def test_revive_restores_the_target(self):
        self.assertEqual(self.blobs(*build(1, 't1', 'ground', 'g', [48, -44], 'a'), *undo(3, 't2', [1]),
                                    {'op': 'revive', 'seq': 5, 'targets': [1], 'undo': 3}), [1])

    def test_undone_redesign_does_not_make_the_issue_fix_landed(self):
        issue, _ = self.snag()
        self.journal(*build(1, '2026-10-26T09:00:00Z', 'ground', 'g1', [48, -44], 'aaa'),
                     *build(3, '2026-10-26T11:00:00Z', 'ground', 'g2', [48, -44], 'bbb'),
                     *undo(5, '2026-10-26T12:00:00Z', [3]))
        L.log_fix(self.root, issue['id'], summary='s', merged_at='2026-10-26T10:00:00Z', checks={'S-001': 'c'})
        self.assertEqual(L.sync(self.root), [])


class ReviewTest(_Root):
    def setUp(self):
        super().setUp()
        self.issue, _ = self.snag()
        self.snag(self.issue['id'], words='grey road')
        self.journal(*build(1, '2026-10-26T09:00:00Z', 'ground', 'g1', [48, -44], 'aaa'),
                     *build(3, '2026-10-26T11:00:00Z', 'ground', 'g2', [48, -44], 'bbb'))
        L.log_fix(self.root, self.issue['id'], summary='load map', merged_at='2026-10-26T10:00:00Z',
                  checks={'S-001': 'plaza brick', 'S-002': 'road tarmac'})
        L.sync(self.root)

    def test_packet_shows_every_snag_with_its_check(self):
        pk = L.review_packet(self.root, self.issue['id'])
        self.assertEqual([s['check'] for s in pk['snags']], ['plaza brick', 'road tarmac'])
        self.assertEqual(pk['snags'][0]['elements'], ['ground 48,-44'])

    def test_all_fixed_confirms(self):
        L.verdict(self.root, self.issue['id'], all_fixed=True)
        self.assertEqual(L.load(self.root)['issues'][0]['status'], 'confirmed')

    def test_any_not_fixed_returns_to_open_and_flags_the_snag(self):
        got = L.verdict(self.root, self.issue['id'], fixed=['S-001'], not_fixed=['S-002'])
        self.assertEqual(got['status'], 'open')
        self.assertEqual([s['resolution'] for s in got['snags']], ['fixed', 'unresolved'])

    def test_partial_verdict_is_refused(self):
        with self.assertRaises(L.IssueError):
            L.verdict(self.root, self.issue['id'], fixed=['S-001'])

    def test_verdict_needs_a_landed_fix(self):
        other, _ = self.snag(title='Roofs', words='no greebles', elements=[FEATURE])
        with self.assertRaises(L.IssueError):
            L.verdict(self.root, other['id'], all_fixed=True)

    def test_sync_does_not_repromote_after_a_verdict_or_a_regression(self):
        L.verdict(self.root, self.issue['id'], fixed=['S-001'], not_fixed=['S-002'])
        self.assertEqual(L.sync(self.root), [])
        self.assertEqual(L.load(self.root)['issues'][0]['status'], 'open')
        L.log_fix(self.root, self.issue['id'], summary='again', merged_at='2026-10-26T10:30:00Z',
                  checks={'S-002': 'road tarmac'})
        self.assertEqual(L.sync(self.root), [self.issue['id']])
        L.verdict(self.root, self.issue['id'], all_fixed=True)
        self.snag(self.issue['id'], words='lawn again')
        self.assertEqual(L.sync(self.root), [])
        self.assertEqual(L.load(self.root)['issues'][0]['status'], 'open')

    def test_ids_are_forgiving(self):
        self.assertEqual(L.find_issue(L.load(self.root), 'I-1')['id'], 'I-001')
        self.assertEqual(L.find_issue(L.load(self.root), '1')['id'], 'I-001')
        with self.assertRaises(L.IssueError):
            L.find_issue(L.load(self.root), 'abc')

    def test_new_fix_resets_the_snags_it_covers(self):
        L.verdict(self.root, self.issue['id'], fixed=['S-001'], not_fixed=['S-002'])
        L.log_fix(self.root, self.issue['id'], summary='again', merged_at='2026-10-27T10:00:00Z',
                  checks={'S-002': 'road tarmac'})
        got = L.load(self.root)['issues'][0]
        self.assertEqual([s['resolution'] for s in got['snags']], ['fixed', None])
        self.assertEqual(got['status'], 'open')

    def test_fix_on_a_confirmed_issue_reopens_it(self):
        L.verdict(self.root, self.issue['id'], all_fixed=True)
        L.log_fix(self.root, self.issue['id'], summary='more', merged_at='2026-10-27T10:00:00Z',
                  checks={'S-001': 'x'})
        self.assertEqual(L.load(self.root)['issues'][0]['status'], 'open')
        self.assertTrue(any('not agreed fixed' in m for m in L.verify(self.root)) is False)


class RetagTest(_Root):
    def retag(self, snag_id='S-001', **kwargs):
        kwargs.setdefault('from_element', 'feature:old')
        kwargs.setdefault('to_element', 'feature:new')
        kwargs.setdefault('reason', 'owner approved the replacement plan')
        return L.retag_snag(self.root, snag_id, **kwargs)

    def test_replacement_requires_a_newer_landed_changed_build(self):
        before = build(1, '2026-10-26T09:00:00Z', 'feature', 'new', [48, -44], 'aaa')
        after = build(3, '2026-10-26T11:00:00Z', 'feature', 'new', [48, -44], 'bbb')
        cases = [
            ('redesigned', before + after),
            ('not-rebuilt', before),
            ('not-rebuilt', before + undo(3, '2026-10-26T12:00:00Z', [1])),
            ('not-rebuilt', before + after + undo(5, '2026-10-26T12:00:00Z', [3])),
            ('not-rebuilt', before + build(3, '2026-10-26T10:00:00Z', 'feature', 'new', [48, -44], 'bbb')),
            ('not-rebuilt', before + build(3, '2026-10-26T11:00:00Z', 'feature', 'new', [48, -44],
                                          'bbb', status='mismatched')),
            ('rerun-unchanged', before + build(3, '2026-10-26T11:00:00Z', 'feature', 'new', [48, -44], 'aaa')),
        ]
        for expected, journal in cases:
            with self.subTest(expected=expected, journal=journal):
                issue, snag = self.snag(elements=[L.parse_element('feature:old')])
                L.log_fix(self.root, issue['id'], summary='fix', merged_at='2026-10-26T10:00:00Z',
                          checks={snag['id']: 'frontage matches the reference'})
                self.journal(*journal)
                original = L.find_issue(L.load(self.root), issue['id'])
                self.assertEqual(L.rebuild_report(self.root, original)['elements'], [('feature old', 'not-rebuilt')])
                changed = self.retag(snag['id'])
                report = L.rebuild_report(self.root, changed)
                self.assertEqual(report['elements'], [('feature new', expected)])
                self.assertEqual(report['ready'], expected == 'redesigned')
                L.sync(self.root)
                persisted = L.find_issue(L.load(self.root), issue['id'])
                self.assertEqual(persisted['status'], 'fix-landed' if expected == 'redesigned' else 'open')
                self.assertIsNone(persisted['snags'][0]['resolution'])
                self.assertEqual(L.verify(self.root), [])

    def test_preserves_evidence_unrelated_elements_snags_and_fix_history(self):
        issue, _ = self.snag(elements=[GROUND, L.parse_element('feature:old'), FEATURE],
                             pos=[1, 2, 3], facing=[90, 0], cell=[48, -44], agent_notes='notes')
        self.snag(issue_id=issue['id'], words='separate evidence', source='agent', confidence='suspected')
        L.log_fix(self.root, issue['id'], summary='fix', merged_at='2026-10-26T10:00:00Z',
                  checks={'S-001': 'check one', 'S-002': 'check two'})
        original = L.load(self.root)
        expected = deepcopy(original)
        changed = self.retag(reason='specific replacement reason')
        expected_issue = expected['issues'][0]
        expected_issue['snags'][0]['elements'][1] = L.parse_element('feature:new')
        expected_issue['updated'] = changed['updated']
        event = changed['history'][-1]
        self.assertEqual(event['event'], 'snag-retagged')
        self.assertEqual(event['detail'], 'S-001: feature old -> feature new; specific replacement reason')
        self.assertTrue(event['ts'])
        expected_issue['history'].append(event)
        self.assertEqual(L.load(self.root), expected)
        self.assertEqual(L.verify(self.root), [])

    def test_de_duplicates_existing_target_on_either_side(self):
        old, new = L.parse_element('feature:old'), L.parse_element('feature:new')
        for elements in ([old, GROUND, new], [new, GROUND, old]):
            with self.subTest(elements=elements):
                _, snag = self.snag(elements=elements)
                changed = self.retag(snag['id'])
                self.assertEqual(changed['snags'][0]['elements'], [new, GROUND])
        self.assertEqual(L.verify(self.root), [])

    def test_parsed_layer_match_and_cross_kind_replacement(self):
        self.snag(elements=[GROUND, FEATURE])
        changed = self.retag(from_element='ground:048, -044', to_element='feature:new')
        self.assertEqual(changed['snags'][0]['elements'], [L.parse_element('feature:new'), FEATURE])
        self.assertEqual(L.verify(self.root), [])

    def test_invalid_requests_leave_records_unchanged(self):
        self.snag(elements=[L.parse_element('feature:old-longer')])
        for kwargs in ({}, {'reason': ''}, {'reason': '  '}, {'from_element': 'ground:48,-44'},
                       {'from_element': 'bad'}, {'to_element': 'trees:bad'}, {'snag_id': 'S-999'}):
            with self.subTest(kwargs=kwargs):
                before = L.issues_path(self.root).read_bytes()
                with self.assertRaises(L.IssueError):
                    self.retag(**kwargs)
                self.assertEqual(L.issues_path(self.root).read_bytes(), before)
                self.assertFalse(L.closed_path(self.root).exists())

    def test_refuses_closed_and_archived_issues_without_writes(self):
        for status in ('confirmed', 'wontfix', 'open'):
            for archived in (False, True):
                if status == 'open' and not archived:
                    continue
                with self.subTest(status=status, archived=archived):
                    issue, snag = self.snag(elements=[L.parse_element('feature:old')])
                    L.set_wontfix(self.root, issue['id'], 'closed')
                    if archived:
                        L.archive(self.root)
                    store = L.load(self.root, include_closed=True)
                    L.find_issue(store, issue['id'])['status'] = status
                    if archived and status == 'open':
                        # Even a malformed open record in the archive must not be retagged.
                        closed = json.loads(L.closed_path(self.root).read_text())
                        next(it for it in closed['issues'] if it['id'] == issue['id'])['status'] = status
                        L.closed_path(self.root).write_text(json.dumps(closed))
                    else:
                        L.save(self.root, store)
                    paths = [L.issues_path(self.root), L.closed_path(self.root)]
                    before = [p.read_bytes() if p.exists() else None for p in paths]
                    with self.assertRaisesRegex(L.IssueError, 'closed or archived'):
                        self.retag(snag['id'])
                    self.assertEqual([p.read_bytes() if p.exists() else None for p in paths], before)

    def test_landed_demotion_preserves_all_fix_flags_then_syncs(self):
        for qualifies in (True, False):
            with self.subTest(qualifies=qualifies):
                issue, snag = self.snag(elements=[L.parse_element('feature:old')])
                for number in range(3):
                    L.log_fix(self.root, issue['id'], summary=f'fix {number}', merged_at='2026-10-26T10:00:00Z',
                              checks={snag['id']: 'check'})
                store = L.load(self.root)
                it = L.find_issue(store, issue['id'])
                it['fixes'][0]['judged'] = True
                it['fixes'][2]['withdrawn'] = True
                it['fixes'][2]['withdrawn_reason'] = 'wrong log'
                L.save(self.root, store)
                self.journal(*build(1, '2026-10-26T11:00:00Z', 'feature', 'old', [48, -44], 'aaa'),
                             *build(3, '2026-10-26T11:00:00Z' if qualifies else '2026-10-26T09:00:00Z',
                                    'feature', 'new', [48, -44], 'bbb'))
                L.sync(self.root)
                original = L.find_issue(L.load(self.root), issue['id'])
                self.assertEqual(original['status'], 'fix-landed')
                changed = self.retag(snag['id'])
                self.assertEqual(changed['status'], 'open')
                self.assertEqual(changed['fixes'], original['fixes'])
                self.assertEqual(L.active_fix(changed)['id'], 'F-2')
                moved = L.sync(self.root)
                self.assertEqual(issue['id'] in moved, qualifies)
                persisted = L.find_issue(L.load(self.root), issue['id'])
                self.assertEqual(persisted['status'], 'fix-landed' if qualifies else 'open')
                self.assertEqual(persisted['fixes'], original['fixes'])
                self.assertEqual(L.verify(self.root), [])

    def test_accepted_individual_verdict_survives_retag_and_normal_sync(self):
        issue, _ = self.snag(elements=[L.parse_element('feature:old')])
        self.snag(issue_id=issue['id'])
        self.journal(*build(1, '2026-10-26T11:00:00Z', 'feature', 'old', [48, -44], 'aaa'),
                     *build(3, '2026-10-26T11:00:00Z', 'ground', 'g1', [48, -44], 'bbb'))
        L.log_fix(self.root, issue['id'], summary='first', merged_at='2026-10-26T10:00:00Z',
                  checks={'S-001': 'frontage', 'S-002': 'plaza'})
        L.sync(self.root)
        L.verdict(self.root, issue['id'], fixed=['S-001'], not_fixed=['S-002'])
        original = L.find_issue(L.load(self.root), issue['id'])
        changed = self.retag()
        self.assertEqual(changed['fixes'], original['fixes'])
        self.assertEqual([s['resolution'] for s in changed['snags']], ['fixed', 'unresolved'])
        self.assertEqual(L.sync(self.root), [])   # judged fix stays judged
        L.log_fix(self.root, issue['id'], summary='second', merged_at='2026-10-26T10:30:00Z',
                  checks={'S-002': 'plaza'})
        self.assertEqual(L.sync(self.root), [issue['id']])  # accepted uncovered snag remains accepted
        packet = L.review_packet(self.root, issue['id'])
        self.assertEqual(packet['snags'][0]['resolution'], 'fixed')
        self.assertEqual(packet['snags'][0]['check'], 'frontage')
        self.assertEqual([s['fix'] for s in packet['snags']], ['F-1', 'F-2'])
        self.assertEqual(L.verify(self.root), [])

    def test_earlier_fix_still_covers_its_snag_after_retag(self):
        issue, _ = self.snag(elements=[L.parse_element('feature:old')])
        self.snag(issue_id=issue['id'])
        L.log_fix(self.root, issue['id'], summary='earlier', merged_at='2026-10-26T10:00:00Z',
                  checks={'S-001': 'frontage'})
        L.log_fix(self.root, issue['id'], summary='latest', merged_at='2026-10-26T10:30:00Z',
                  checks={'S-002': 'plaza'})
        self.journal(*build(1, '2026-10-26T11:00:00Z', 'feature', 'new', [48, -44], 'aaa'),
                     *build(3, '2026-10-26T11:00:00Z', 'ground', 'g1', [48, -44], 'bbb'))
        changed = self.retag()
        report = L.rebuild_report(self.root, changed)
        self.assertEqual([f['id'] for f in report['fixes']], ['F-1', 'F-2'])
        self.assertEqual(report['elements'], [('feature new', 'redesigned'), ('ground 48,-44', 'redesigned')])
        self.assertEqual(report['uncovered'], [])
        self.assertTrue(report['ready'])
        self.assertEqual(L.sync(self.root), [issue['id']])
        self.assertEqual(L.review_packet(self.root, issue['id'])['snags'][0]['check'], 'frontage')
        self.assertEqual(L.verify(self.root), [])


class PerSnagFixTest(_Root):
    """S-001 sits on the ground cell, S-002 on the feature; each has its own fix entry."""

    def setUp(self):
        super().setUp()
        self.issue, _ = self.snag()
        self.snag(self.issue['id'], words='flat frontage', elements=[FEATURE])
        self.lines = []
        self.seq = 1

    def fix(self, snag_id, hour, check='check'):
        L.log_fix(self.root, self.issue['id'], summary=f'fix at {hour}', merged_at=f'2026-10-26T{hour}:00:00Z',
                  checks={snag_id: check})

    def rebuild(self, el, hour):
        pass_, plan = ('feature', el['id']) if el['kind'] == 'feature' else ('ground', 'g')
        self.lines += build(self.seq, f'2026-10-26T{hour}:00:00Z', pass_, plan, [48, -44], f'blob{self.seq}')
        self.seq += 2
        self.journal(*self.lines)

    def stored(self):
        return L.find_issue(L.load(self.root), self.issue['id'])

    def test_each_element_waits_for_its_own_snags_merge_time(self):
        self.fix('S-001', '10')
        self.fix('S-002', '12')
        self.rebuild(GROUND, '11')                    # after F-1: enough for S-001
        self.rebuild(FEATURE, '11')                   # before F-2: not enough for S-002
        self.assertEqual(L.rebuild_report(self.root, self.stored())['elements'],
                         [('ground 48,-44', 'redesigned'), ('feature q001_jubilee', 'not-rebuilt')])
        self.assertEqual(L.sync(self.root), [])
        self.rebuild(FEATURE, '13')
        self.assertEqual(L.sync(self.root), [self.issue['id']])
        self.assertEqual(self.stored()['history'][-1]['detail'], 'F-1, F-2')

    def test_last_logged_fix_wins_over_a_later_merge_time(self):
        self.fix('S-001', '12')
        self.fix('S-001', '10')
        self.fix('S-002', '10')
        self.rebuild(GROUND, '11')
        self.rebuild(FEATURE, '11')
        self.assertEqual(L.sync(self.root), [self.issue['id']])
        self.assertEqual(self.stored()['history'][-1]['detail'], 'F-2, F-3')

    def test_shared_element_waits_for_the_later_merge(self):
        self.snag(self.issue['id'], words='grey road')          # S-003, also on the ground cell
        self.fix('S-003', '12')
        self.fix('S-001', '10')
        self.fix('S-002', '10')
        self.rebuild(GROUND, '11')
        self.rebuild(FEATURE, '11')
        self.assertIn(('ground 48,-44', 'not-rebuilt'),
                      L.rebuild_report(self.root, self.stored())['elements'])
        self.assertEqual(L.sync(self.root), [])
        self.rebuild(GROUND, '13')
        self.assertEqual(L.sync(self.root), [self.issue['id']])

    def test_withdrawing_a_snags_only_fix_leaves_it_uncovered(self):
        self.fix('S-001', '10')
        self.fix('S-002', '10')
        self.rebuild(GROUND, '11')
        self.rebuild(FEATURE, '11')
        L.sync(self.root)
        L.unfix(self.root, self.issue['id'], 'F-2', reason='wrongly claimed')
        report = L.rebuild_report(self.root, self.stored())
        self.assertEqual(report['uncovered'], ['S-002'])
        self.assertEqual(L.sync(self.root), [])

    def test_new_fix_on_a_landed_issue_keeps_the_other_snags_covered(self):
        self.fix('S-001', '10')
        self.fix('S-002', '10')
        self.rebuild(GROUND, '11')
        self.rebuild(FEATURE, '11')
        L.sync(self.root)
        self.fix('S-002', '12')
        got = self.stored()
        self.assertEqual(got['status'], 'open')
        self.assertEqual([f['judged'] for f in got['fixes']], [False, False, False])
        self.assertEqual(L.rebuild_report(self.root, got)['uncovered'], [])
        self.rebuild(FEATURE, '13')
        self.assertEqual(L.sync(self.root), [self.issue['id']])

    def test_partial_verdict_stops_earlier_fixes_covering_unresolved_snags(self):
        self.snag(self.issue['id'], words='grey road')          # S-003, on the ground cell
        for sid in ('S-001', 'S-002', 'S-003'):
            self.fix(sid, '10')
        self.rebuild(GROUND, '11')
        self.rebuild(FEATURE, '11')
        L.sync(self.root)
        L.verdict(self.root, self.issue['id'], fixed=['S-001'], not_fixed=['S-002', 'S-003'])
        report = L.rebuild_report(self.root, self.stored())
        self.assertEqual((report['fixes'], report['elements'], report['uncovered']),
                         ([], [], ['S-002', 'S-003']))
        self.fix('S-002', '12')
        self.rebuild(FEATURE, '13')
        self.assertEqual(L.rebuild_report(self.root, self.stored())['uncovered'], ['S-003'])
        self.assertEqual(L.sync(self.root), [])

    def test_confirming_judges_every_contributing_fix(self):
        self.fix('S-001', '10')
        self.fix('S-002', '10')
        self.rebuild(GROUND, '11')
        self.rebuild(FEATURE, '11')
        L.sync(self.root)
        got = L.verdict(self.root, self.issue['id'], all_fixed=True)
        self.assertEqual([f['judged'] for f in got['fixes']], [True, True])

    def test_review_packet_gives_each_snag_its_own_check(self):
        self.fix('S-001', '10', check='plaza brick')
        self.fix('S-002', '10', check='frontage detail')
        packet = L.review_packet(self.root, self.issue['id'])
        self.assertEqual([(s['check'], s['fix']) for s in packet['snags']],
                         [('plaza brick', 'F-1'), ('frontage detail', 'F-2')])
        self.assertEqual([(f['id'], f['summary']) for f in packet['fixes']],
                         [('F-1', 'fix at 10'), ('F-2', 'fix at 10')])
        L.unfix(self.root, self.issue['id'], 'F-2', reason='wrongly claimed')
        packet = L.review_packet(self.root, self.issue['id'])
        self.assertEqual((packet['snags'][1]['check'], packet['snags'][1]['fix']), ('(not covered by a fix)', None))

    def test_moving_a_snag_off_a_landed_issue_keeps_it_landed_while_the_rest_are_covered(self):
        self.fix('S-001', '10')
        self.fix('S-002', '10')
        self.rebuild(GROUND, '11')
        self.rebuild(FEATURE, '11')
        L.sync(self.root)
        L.move_snag(self.root, 'S-002', to_issue=None, new_title='Frontage')   # F-2 was the last fix
        self.assertEqual(self.stored()['status'], 'fix-landed')
        self.assertEqual(L.verdict(self.root, self.issue['id'], all_fixed=True)['status'], 'confirmed')


class RestructureTest(_Root):
    def test_move_to_new_issue_splits(self):
        issue, _ = self.snag()
        self.snag(issue['id'], words='roof has no greebles')
        dest = L.move_snag(self.root, 'S-002', to_issue=None, new_title='Roofs lack detail')
        self.assertEqual(dest['id'], 'I-002')
        self.assertEqual(len(L.load(self.root)['issues'][0]['snags']), 1)

    def test_cannot_empty_an_issue_by_moving_its_last_snag(self):
        self.snag()
        with self.assertRaises(L.IssueError):
            L.move_snag(self.root, 'S-001', to_issue=None, new_title='x')

    def test_merge_folds_snags_and_removes_the_absorbed_issue(self):
        a, _ = self.snag()
        b, _ = self.snag(title='Grey roads', words='grey road')
        got = L.merge_issues(self.root, a['id'], b['id'])
        self.assertEqual(len(got['snags']), 2)
        self.assertEqual([i['id'] for i in L.load(self.root)['issues']], [a['id']])
        self.assertEqual(L.verify(self.root), [])


class FixIdTest(_Root):
    """A fix id is never handed out twice on one issue."""

    def setUp(self):
        super().setUp()
        self.issue, _ = self.snag()
        self.snag(self.issue['id'], words='grey road')

    def fix(self, snag_id, issue_id=None):
        return L.log_fix(self.root, issue_id or self.issue['id'], summary=f'fix {snag_id}',
                         merged_at='2026-10-26T10:00:00Z', checks={snag_id: 'c'})['id']

    def move(self, snag_id):
        L.move_snag(self.root, snag_id, to_issue=None, new_title='Split')

    def ids(self):
        return [f['id'] for f in L.load(self.root)['issues'][0]['fixes']]

    def test_a_fix_dropped_by_a_move_does_not_free_its_number(self):
        self.fix('S-001')
        self.fix('S-002')
        self.move('S-001')                         # F-1 goes, F-2 stays
        self.assertEqual(self.fix('S-002'), 'F-3')
        self.assertEqual(self.ids(), ['F-2', 'F-3'])
        L.unfix(self.root, self.issue['id'], 'F-3', reason='wrong')
        self.assertEqual([f['withdrawn'] for f in L.load(self.root)['issues'][0]['fixes']], [False, True])

    def test_dropping_the_newest_fix_does_not_free_its_number(self):
        self.fix('S-001')
        self.fix('S-002')
        self.move('S-002')
        self.assertEqual(self.fix('S-001'), 'F-3')

    def test_a_record_without_the_mark_recovers_dropped_numbers_from_history(self):
        self.fix('S-001')
        self.fix('S-002')
        self.move('S-002')
        path = L.issues_path(self.root)
        data = json.loads(path.read_text())
        del data['issues'][0]['next_fix']          # as written before the mark existed
        path.write_text(json.dumps(data))
        self.assertEqual(self.fix('S-001'), 'F-3')

    def test_numbers_named_in_a_fix_summary_are_not_counted(self):
        L.log_fix(self.root, self.issue['id'], summary='redo F-40', merged_at='2026-10-26T10:00:00Z',
                  checks={'S-001': 'c'})
        self.assertEqual(self.fix('S-002'), 'F-2')

    def test_merge_numbers_absorbed_fixes_past_every_used_number(self):
        self.fix('S-001')
        self.fix('S-002')
        self.move('S-001')                         # the kept issue now holds only F-2
        other, snag = self.snag(title='Grey roads', words='grey road again')
        self.fix(snag['id'], other['id'])
        L.merge_issues(self.root, self.issue['id'], other['id'])
        self.assertEqual(self.ids(), ['F-2', 'F-3'])
        self.move(snag['id'])                      # drops the merged-in F-3
        self.assertEqual(self.fix('S-002'), 'F-4')


class MoveFromLandedTest(_Root):
    def test_moving_the_only_covered_snag_reopens_the_source(self):
        issue, _ = self.snag()
        self.snag(issue['id'], words='grey road')
        L.log_fix(self.root, issue['id'], summary='s', merged_at='2026-10-26T10:00:00Z', checks={'S-001': 'c'})
        self.journal(*build(1, '2026-10-26T09:00:00Z', 'ground', 'g1', [48, -44], 'aaa'),
                     *build(3, '2026-10-26T11:00:00Z', 'ground', 'g2', [48, -44], 'bbb'))
        # S-002 is uncovered by the fix, so it cannot reach fix-landed yet
        self.assertEqual(L.sync(self.root), [])
        L.move_snag(self.root, 'S-001', to_issue=None, new_title='Plaza')
        src = L.load(self.root)['issues'][0]
        self.assertEqual((src['status'], src['fixes']), ('open', []))
        with self.assertRaises(L.IssueError):
            L.verdict(self.root, src['id'], all_fixed=True)


class WontfixMoveTest(_Root):
    def test_splitting_a_snag_off_a_wontfix_issue_keeps_it_wontfix(self):
        issue, _ = self.snag()
        self.snag(issue['id'], words='grey road')
        L.set_wontfix(self.root, issue['id'], 'not worth it')
        L.move_snag(self.root, 'S-001', to_issue=None, new_title='Plaza')
        self.assertEqual(L.load(self.root)['issues'][0]['status'], 'wontfix')


class MatchTest(_Root):
    def test_same_element_and_wording_ranks_first_and_closed_issues_are_included(self):
        a, _ = self.snag(title='Ground ignores plazas', words='brick plaza shown as grass')
        self.snag(title='Roofs lack detail', words='no greebles on roofs', elements=[FEATURE])
        self.land_and_confirm(a['id'])
        got = L.match(self.root, words='plaza is grass not brick', elements=[GROUND])
        self.assertEqual(got[0]['title'], 'Ground ignores plazas')
        self.assertTrue(got[0]['confirmed'])
        self.assertTrue(any('same element' in w for w in got[0]['why']))
        self.assertEqual(got[0]['snags'][0]['image'], 'issues/img/S-001.png')

    def test_no_overlap_gives_no_candidates(self):
        self.snag(words='brick plaza shown as grass')
        self.assertEqual(L.match(self.root, words='window frames', elements=[L.parse_element('trees:1,1')]), [])


class DigestVerifyTest(_Root):
    def test_digest_counts_and_verify_catches_a_missing_picture(self):
        self.snag()
        self.assertEqual(L.digest(self.root), 'issues: 1 open, 0 fixes ready for your review, 0 held')
        (self.root / 'registry' / 'issues' / 'img' / 'S-001.png').unlink()
        self.assertTrue(any('picture missing' in m for m in L.verify(self.root)))

    def test_parse_element_rejects_junk(self):
        for bad in ('wall:1,2', 'ground:x', 'feature:', 'trees'):
            with self.assertRaises(L.IssueError):
                L.parse_element(bad)


class UnfixTest(_Root):
    def setUp(self):
        super().setUp()
        self.issue, _ = self.snag()
        self.journal(*build(1, '2026-10-26T09:00:00Z', 'ground', 'g1', [48, -44], 'aaa'),
                     *build(3, '2026-10-26T11:00:00Z', 'ground', 'g2', [48, -44], 'bbb'))
        L.log_fix(self.root, self.issue['id'], summary='premature', merged_at='2026-10-26T10:00:00Z',
                  checks={'S-001': 'plaza brick'}, ticket='#128')
        L.sync(self.root)

    def test_unfix_keeps_the_log_and_marks_the_fix_withdrawn(self):
        fx = L.unfix(self.root, self.issue['id'], 'F-1', reason='check not met until #140')
        self.assertEqual(fx['id'], 'F-1')
        self.assertTrue(fx['withdrawn'])
        self.assertEqual(fx['withdrawn_reason'], 'check not met until #140')
        got = L.load(self.root)['issues'][0]
        self.assertEqual(len(got['fixes']), 1)
        self.assertEqual(got['fixes'][0]['summary'], 'premature')
        self.assertEqual(got['status'], 'open')
        self.assertEqual(L.sync(self.root), [])
        rep = L.rebuild_report(self.root, got)
        self.assertIsNone(rep)  # no active fix left

    def test_unfix_needs_a_reason(self):
        with self.assertRaises(L.IssueError):
            L.unfix(self.root, self.issue['id'], 'F-1', reason='  ')

    def test_unfix_unknown_fix_is_refused(self):
        with self.assertRaises(L.IssueError):
            L.unfix(self.root, self.issue['id'], 'F-9', reason='nope')


class HoldTest(_Root):
    def setUp(self):
        super().setUp()
        self.tool = Path(tempfile.mkdtemp())
        (self.tool / 'tasks').mkdir()
        (self.tool / 'tasks' / 'done.json').write_text(json.dumps({'_comment': '', 'tasks': []}) + '\n')
        self.addCleanup(lambda: __import__('shutil').rmtree(self.tool, ignore_errors=True))
        self.issue, _ = self.snag()
        self.journal(*build(1, '2026-10-26T09:00:00Z', 'ground', 'g1', [48, -44], 'aaa'),
                     *build(3, '2026-10-26T11:00:00Z', 'ground', 'g2', [48, -44], 'bbb'))
        L.log_fix(self.root, self.issue['id'], summary='order check', merged_at='2026-10-26T10:00:00Z',
                  checks={'S-001': 'cell refuses trees until features planned'}, ticket='#128')
        L.sync(self.root)
        self.assertEqual(L.load(self.root)['issues'][0]['status'], 'fix-landed')

    def test_hold_hides_fix_landed_from_digest_and_blocks_sync(self):
        L.hold(self.root, self.issue['id'], until='#140')
        got = L.load(self.root)['issues'][0]
        self.assertEqual(got['hold_until'], '#140')
        self.assertEqual(got['status'], 'fix-landed')  # status kept; digest skips it
        self.assertEqual(L.digest(self.root, tool_root=self.tool),
                         'issues: 0 open, 0 fixes ready for your review, 1 held')
        # a second open issue still syncs; the held one does not re-enter promotion
        other, _ = self.snag(title='Other', words='other problem')
        L.log_fix(self.root, other['id'], summary='x', merged_at='2026-10-26T10:00:00Z',
                  checks={'S-002': 'c'})
        self.assertEqual(L.sync(self.root, tool_root=self.tool), [other['id']])
        held = next(i for i in L.load(self.root)['issues'] if i['id'] == self.issue['id'])
        self.assertEqual(held['status'], 'fix-landed')

    def test_hold_blocks_promotion_while_ticket_is_open(self):
        open_issue, _ = self.snag(title='Waiting', words='still open for a hold')
        L.log_fix(self.root, open_issue['id'], summary='early', merged_at='2026-10-26T10:00:00Z',
                  checks={'S-002': 'looks right'})
        L.hold(self.root, open_issue['id'], until='#140')
        self.assertEqual(L.sync(self.root, tool_root=self.tool), [])
        self.assertEqual(L.load(self.root)['issues'][1]['status'], 'open')

    def test_hold_lifts_when_ticket_is_archived(self):
        L.hold(self.root, self.issue['id'], until='#140')
        (self.tool / 'tasks' / 'done.json').write_text(
            json.dumps({'_comment': '', 'tasks': [{'id': 140, 'title': 'next refuses'}]}) + '\n')
        self.assertEqual(L.digest(self.root, tool_root=self.tool),
                         'issues: 0 open, 1 fixes ready for your review, 0 held')

    def test_hold_needs_until_ticket(self):
        with self.assertRaises(L.IssueError):
            L.hold(self.root, self.issue['id'], until='')
        with self.assertRaises(L.IssueError):
            L.hold(self.root, self.issue['id'], until='not-a-ticket')


class ArchiveTest(_Root):
    def closed(self, *, confirmed=False, title='Closed'):
        issue, snag = self.snag(title=title)
        if confirmed:
            self.land_and_confirm(issue['id'], snag['id'])
        else:
            L.set_wontfix(self.root, issue['id'], 'owner closed it')
        return issue['id'], snag['id']

    def all(self):
        return L.load(self.root, include_closed=True)

    def test_archive_preserves_records_and_counters_and_moves_only_closed(self):
        confirmed, _ = self.closed(confirmed=True)
        wontfix, _ = self.closed()
        opened, _ = self.snag(title='Open')
        ready, snag = self.snag(title='Ready')
        L.log_fix(self.root, ready['id'], summary='fix', merged_at='2026-10-26T10:00:00Z',
                  checks={snag['id']: 'look'})
        L.sync(self.root)
        before = L.load(self.root)
        digest = L.digest(self.root)
        self.assertEqual(L.archive(self.root), 2)
        self.assertEqual(L.archive(self.root), 0)
        live = L.load(self.root)
        closed = json.loads(L.closed_path(self.root).read_text())
        self.assertEqual(set(closed), {'version', 'issues'})
        self.assertEqual([i['id'] for i in live['issues']], [opened['id'], ready['id']])
        self.assertEqual([i['id'] for i in closed['issues']], [confirmed, wontfix])
        for original, archived in zip(before['issues'], closed['issues']):
            expected = json.loads(json.dumps(original))
            for s in expected['snags']:
                old = self.root / 'registry' / s['image']
                s['image'] = s['image'].replace('/img/', '/img-closed/')
                self.assertFalse(old.exists())
                self.assertEqual((self.root / 'registry' / s['image']).read_bytes(), b'png')
            self.assertEqual(archived, expected)
        self.assertEqual((live['next_issue'], live['next_snag']),
                         (before['next_issue'], before['next_snag']))
        self.assertEqual(L.digest(self.root), digest)
        self.assertEqual(L.verify(self.root), [])

    def test_closed_held_issue_does_not_change_digest_when_archived(self):
        iid, _ = self.closed()
        L.hold(self.root, iid, until='#999999')
        before = L.digest(self.root)
        self.assertIn('0 held', before)
        L.archive(self.root)
        self.assertEqual(L.digest(self.root), before)

    def test_withdrawing_and_wontfix_find_archived_records(self):
        iid, _ = self.closed(confirmed=True)
        L.archive(self.root)
        L.unfix(self.root, iid, 'F-1', reason='wrong log')
        self.assertTrue(L.find_issue(self.all(), iid)['fixes'][0]['withdrawn'])
        L.set_wontfix(self.root, iid, 'no further work')
        self.assertEqual(L.find_issue(self.all(), iid)['status'], 'wontfix')
        self.assertEqual(L.verify(self.root), [])

    def test_add_to_archived_issue_reopens_and_returns_all_its_pictures(self):
        iid, sid = self.closed(confirmed=True)
        L.archive(self.root)
        issue, snag = self.snag(issue_id=iid, words='regression')
        self.assertEqual(issue['status'], 'open')
        self.assertTrue(snag['regression'])
        self.assertEqual(L.find_issue(L.load(self.root), iid), issue)
        self.assertEqual(json.loads(L.closed_path(self.root).read_text())['issues'], [])
        for s in issue['snags']:
            self.assertTrue(s['image'].startswith('issues/img/'))
            self.assertTrue((self.root / 'registry' / s['image']).exists())
        self.assertEqual(L.verify(self.root), [])

    def test_match_and_metadata_mutations_find_archived_issues(self):
        iid, _ = self.closed()
        L.archive(self.root)
        self.assertEqual(L.match(self.root, words='brick plaza', elements=[GROUND])[0]['issue'], iid)
        L.diagnose(self.root, iid, cause='bad classification')
        L.hold(self.root, iid, until='#196')
        closed = L.find_issue(self.all(), iid)
        self.assertEqual(closed['cause'], 'bad classification')
        self.assertEqual(closed['hold_until'], '#196')
        self.assertEqual(L.load(self.root)['issues'], [])

    def test_fix_on_archived_issue_returns_it_to_live(self):
        iid, sid = self.closed()
        L.archive(self.root)
        L.log_fix(self.root, iid, summary='another fix', merged_at='2026-10-26T10:00:00Z',
                  checks={sid: 'look'})
        self.assertEqual(L.find_issue(L.load(self.root), iid)['status'], 'open')
        self.assertEqual(L.verify(self.root), [])

    def test_merge_across_files_keeps_requested_identity_in_live(self):
        for keep_closed in (False, True):
            with self.subTest(keep_closed=keep_closed):
                iid, _ = self.closed()
                L.archive(self.root)
                live, _ = self.snag(title='Still open')
                keep, absorb = (iid, live['id']) if keep_closed else (live['id'], iid)
                merged = L.merge_issues(self.root, keep, absorb)
                self.assertEqual(merged['id'], keep)
                self.assertEqual(len(merged['snags']), 2)
                self.assertEqual(merged['status'], 'open')
                self.assertEqual(L.find_issue(L.load(self.root), keep), merged)
                self.assertEqual(L.verify(self.root), [])

    def test_move_across_files_preserves_remaining_snags_and_moves_pictures(self):
        src, _ = self.snag(title='Source')
        _, moved = self.snag(issue_id=src['id'], words='different cause')
        L.set_wontfix(self.root, src['id'], 'close')
        L.archive(self.root)
        dest, _ = self.snag(title='Destination')
        L.move_snag(self.root, moved['id'], to_issue=dest['id'], new_title=None)
        self.assertEqual(len(L.find_issue(L.load(self.root), src['id'])['snags']), 1)
        self.assertEqual(len(L.find_issue(L.load(self.root), dest['id'])['snags']), 2)
        self.assertEqual(L.verify(self.root), [])

    def test_archive_all_then_new_ids_keep_increasing(self):
        iid, sid = self.closed()
        L.archive(self.root)
        other, snag = self.snag(title='New')
        self.assertGreater(int(other['id'][2:]), int(iid[2:]))
        self.assertGreater(int(snag['id'][2:]), int(sid[2:]))

    def test_move_between_archived_issues_keeps_source_closed_and_reopens_destination(self):
        src, first = self.snag(title='Source')
        _, moved = self.snag(issue_id=src['id'], words='different cause')
        L.set_wontfix(self.root, src['id'], 'close')
        dest, _ = self.closed(title='Destination')
        L.archive(self.root)
        L.move_snag(self.root, moved['id'], to_issue=dest, new_title=None)
        closed = json.loads(L.closed_path(self.root).read_text())
        self.assertEqual([i['id'] for i in closed['issues']], [src['id']])
        self.assertEqual([s['id'] for s in closed['issues'][0]['snags']], [first['id']])
        live_dest = L.find_issue(L.load(self.root), dest)
        self.assertEqual(live_dest['status'], 'open')
        self.assertIn(moved['id'], [s['id'] for s in live_dest['snags']])
        self.assertEqual(L.verify(self.root), [])

    def test_closed_to_closed_move_failure_preserves_original_source_snags(self):
        from unittest import mock
        for source in ('agent', 'user'):
            with self.subTest(source=source):
                src, _ = self.snag(title='Source')
                _, moved = self.snag(issue_id=src['id'], words='different cause', source=source)
                L.set_wontfix(self.root, src['id'], 'close')
                dest, _ = self.closed(title='Destination')
                L.archive(self.root)
                original_closed = json.loads(L.closed_path(self.root).read_text())
                _, archived_snag = L.find_snag(original_closed, moved['id'])
                original_write = L.write_json
                def fail_live(path, data):
                    if path == L.issues_path(self.root):
                        raise OSError('interrupted')
                    original_write(path, data)
                with mock.patch.object(L, 'write_json', side_effect=fail_live):
                    with self.assertRaises(OSError):
                        L.move_snag(self.root, moved['id'], to_issue=dest, new_title=None)
                persisted = json.loads(L.closed_path(self.root).read_text())
                persisted_src = L.find_issue(persisted, src['id'])
                self.assertIn(moved['id'], [s['id'] for s in persisted_src['snags']])
                self.assertEqual(persisted, original_closed)
                image = archived_snag['image']
                if image:
                    self.assertFalse((self.root / 'registry' / image).exists())
                    self.assertTrue((self.root / 'registry' / image.replace('/img-closed/', '/img/')).exists())
                    self.assertIn(f"{moved['id']}: picture missing ({image})", L.verify(self.root))

    def test_verify_catches_cross_file_duplicates_and_missing_pictures(self):
        iid, sid = self.closed()
        original = L.load(self.root)
        L.archive(self.root)
        L.issues_path(self.root).write_text(json.dumps(original))
        problems = L.verify(self.root)
        self.assertIn(f'duplicate issue id {iid}', problems)
        self.assertIn(f'duplicate snag id {sid}', problems)
        self.assertTrue(any('picture missing' in p for p in problems))

    def test_concurrent_intake_preserves_every_issue_and_counter(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda n: self.snag(title=f'Issue {n}', source='agent'), range(12)))
        store = L.load(self.root)
        self.assertEqual(len(store['issues']), 12)
        self.assertEqual(len({i['id'] for i, s in results}), 12)
        self.assertEqual(len({s['id'] for i, s in results}), 12)
        self.assertEqual((store['next_issue'], store['next_snag']), (13, 13))
        self.assertEqual(L.verify(self.root), [])

    def test_stale_archive_snapshot_refuses_to_overwrite_closed_edit(self):
        iid, _ = self.closed()
        L.archive(self.root)
        stale = self.all()
        L.diagnose(self.root, iid, cause='new archived cause')
        with self.assertRaisesRegex(L.IssueError, 'changed while editing'):
            L.save(self.root, stale)
        self.assertEqual(L.find_issue(self.all(), iid)['cause'], 'new archived cause')

    def test_picture_collision_refuses_before_moving_any_evidence(self):
        iid, sid = self.closed()
        target = self.root / 'registry' / 'issues' / 'img-closed' / f'{sid}.png'
        target.parent.mkdir(parents=True)
        target.write_bytes(b'other evidence')
        with self.assertRaisesRegex(L.IssueError, 'already exists'):
            L.archive(self.root)
        self.assertEqual(target.read_bytes(), b'other evidence')
        source = self.root / 'registry' / 'issues' / 'img' / f'{sid}.png'
        self.assertEqual(source.read_bytes(), b'png')
        self.assertEqual(L.find_issue(L.load(self.root), iid)['id'], iid)

    def test_stale_edit_refuses_to_overwrite_another_writer(self):
        iid, _ = self.closed()
        stale = self.all()
        L.diagnose(self.root, iid, cause='new cause')
        with self.assertRaisesRegex(L.IssueError, 'changed while editing'):
            L.save(self.root, stale)
        self.assertEqual(L.find_issue(self.all(), iid)['cause'], 'new cause')

    def test_write_failure_preserves_records_and_verify_exposes_interrupted_transfer(self):
        from unittest import mock
        iid, _ = self.closed()
        original_write = L.write_json
        def fail_live(path, data):
            if path == L.issues_path(self.root):
                raise OSError('interrupted')
            original_write(path, data)
        with mock.patch.object(L, 'write_json', side_effect=fail_live):
            with self.assertRaises(OSError):
                L.archive(self.root)
        self.assertEqual(L.find_issue(L.load(self.root), iid)['id'], iid)
        self.assertEqual(json.loads(L.closed_path(self.root).read_text())['issues'][0]['id'], iid)
        self.assertTrue(any('duplicate issue' in p for p in L.verify(self.root)))

    def test_reopen_failure_keeps_closed_source_until_live_is_durable(self):
        from unittest import mock
        iid, _ = self.closed()
        L.archive(self.root)
        original_write = L.write_json
        def fail_live(path, data):
            if path == L.issues_path(self.root):
                raise OSError('interrupted')
            original_write(path, data)
        with mock.patch.object(L, 'write_json', side_effect=fail_live):
            with self.assertRaises(OSError):
                self.snag(issue_id=iid)
        self.assertEqual(json.loads(L.closed_path(self.root).read_text())['issues'][0]['id'], iid)
        self.assertTrue(any('picture missing' in p for p in L.verify(self.root)))


class ArchiveCliTest(_Root):
    def command(self, *args):
        import contextlib
        import io
        from unittest import mock
        import issues
        output = io.StringIO()
        with mock.patch.object(issues, 'activate_world_from_args'), contextlib.redirect_stdout(output):
            result = issues.main(['--world', 'unit-test', '--root', str(self.root), *args])
        return result, output.getvalue()

    def test_archive_show_list_all_and_match(self):
        issue, _ = self.snag()
        iid = issue['id']
        L.set_wontfix(self.root, iid, 'close')
        self.assertEqual(self.command('archive'), (0, 'archived 1 closed issues\n'))
        self.assertEqual(self.command('list'), (0, ''))
        self.assertIn(iid, self.command('list', '--all')[1])
        self.assertIn('registry/issues/img-closed/', self.command('show', iid)[1])
        self.assertIn(iid, self.command('match', '--words', 'brick plaza', '--element', 'ground:48,-44')[1])
        self.assertEqual(self.command('verify'), (0, 'issues: OK\n'))

    def test_retag_changes_only_explicit_snag_and_preserves_unrelated_elements(self):
        issue, snag = self.snag(elements=[GROUND, L.parse_element('feature:old'), FEATURE])
        result, output = self.command('retag', snag['id'], '--from', 'feature:old', '--to', 'feature:new',
                                      '--reason', 'owner approved replacement')
        self.assertEqual(result, 0)
        self.assertIn(f"{issue['id']}  [open]", output)
        got = L.find_issue(L.load(self.root), issue['id'])
        self.assertEqual(got['snags'][0]['elements'], [GROUND, L.parse_element('feature:new'), FEATURE])
        self.assertIn('owner approved replacement', got['history'][-1]['detail'])
        self.assertEqual(self.command('verify'), (0, 'issues: OK\n'))

    def test_retag_errors_do_not_write_records(self):
        import contextlib
        import io
        issue, snag = self.snag(elements=[L.parse_element('feature:old')])
        args = ['retag', snag['id'], '--from', 'feature:old', '--to', 'feature:new', '--reason', 'mapping']
        for failure in ('mismatch', 'no-reason', 'closed', 'archived'):
            with self.subTest(failure=failure):
                request = args.copy()
                if failure == 'mismatch':
                    request[3] = 'feature:old-prefix'
                elif failure == 'no-reason':
                    request[-1] = '  '
                elif failure == 'closed':
                    L.set_wontfix(self.root, issue['id'], 'close')
                else:
                    L.archive(self.root)
                paths = [L.issues_path(self.root), L.closed_path(self.root)]
                before = [p.read_bytes() if p.exists() else None for p in paths]
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    result, output = self.command(*request)
                self.assertEqual(result, 2)
                self.assertEqual(output, '')
                self.assertIn('issues error:', stderr.getvalue())
                self.assertEqual([p.read_bytes() if p.exists() else None for p in paths], before)

    def test_retag_help_documents_required_arguments_and_live_scope(self):
        import contextlib
        import io
        import issues
        output = io.StringIO()
        with contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as exited:
            issues.main(['--world', 'unit-test', '--root', str(self.root), 'retag', '--help'])
        self.assertEqual(exited.exception.code, 0)
        for argument in ('--from', '--to', '--reason'):
            self.assertIn(argument, output.getvalue())
        self.assertIn('retag  S-007 --from feature:old --to feature:new --reason TEXT', issues.__doc__)
        self.assertIn('owner approval during sherlock', issues.__doc__)


if __name__ == '__main__':
    unittest.main()
