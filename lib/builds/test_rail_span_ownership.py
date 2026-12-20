"""A rail-carrying span shares its ways with the railway line; its abutments come from landed lines (#643).

Synthetic evidence only: no live world, no AI, no real tunnel data.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import combined_features as CFE
import crossing_feature as CF
import feature_kinds as FK
import structure_feature as S
from journal_testkit import JournalWorld
from test_structure_feature import RAIL_BRIDGE, END_A, END_B, ground, line_meta, record, way

# A two-bore tunnel on one pair of tracks, long enough to cross several cells.
BORE = [way(11, [(20, 50), (60, 50)], railway='rail', tunnel='yes', layer='-1')]


def member(osm_id=1, ways=RAIL_BRIDGE):
    return {'structure': record(ways, osm_id)}


def proposal(name, *members):
    return {'kind': 'structure', 'id': name, 'name': name, 'members': list(members)}


def railway_group(name, *ways):
    return {'kind': 'railway', 'id': name, 'refs': list(ways)}


def gap_meta(kind, ends, line_id='line-one', source=None):
    """Railway metadata holding one gap with the given rail ends."""
    return {'kind': 'railway', 'boxes': [[0, 0, 127, 127]], 'line_ids': [line_id], 'joins': [],
            'junctions': [], 'gaps': [{'kind': kind, 'source': source, 'line_id': line_id,
                                       'track_index': 0, 'ends': ends, 'where': list(ends[0]['at']),
                                       'columns': []}]}


class SharedRefs(unittest.TestCase):
    def test_only_rail_carrying_members_share_their_ways(self):
        rail = proposal('structure_1', member(1))
        road = proposal('structure_2', {'structure': record(
            [way(7, [(20, 50), (30, 50)], highway='primary', bridge='yes', layer='1')], 7)})
        self.assertEqual(FK.rail_span_refs(rail), {'w1'})
        self.assertEqual(FK.rail_span_refs(road), set())
        self.assertEqual(FK.rail_span_refs({'kind': 'group', 'members': [member(1)]}), set())
        self.assertEqual(FK.rail_span_refs({}), set())

    def test_railway_groups_keep_the_ways_of_a_rail_tunnel(self):
        tunnel = proposal('structure_44_m20_1', member(11, BORE))
        groups = [railway_group(f'railway_{c}', '11', '90') for c in (42, 43)]
        kept, withheld = CFE.proposal_claims([tunnel, *groups])
        self.assertEqual({i['id'] for i in kept}, {'structure_44_m20_1', 'railway_42', 'railway_43'})
        self.assertEqual(withheld, [])

    def test_a_railway_group_is_still_withheld_for_a_road_span_it_shares(self):
        road = proposal('structure_3', {'structure': record(
            [way(7, [(20, 50), (30, 50)], highway='primary', bridge='yes', layer='1')], 7)})
        kept, withheld = CFE.proposal_claims([road, railway_group('railway_a', '7')])
        self.assertEqual([i['id'] for i in kept], ['structure_3'])
        self.assertEqual([w['id'] for w in withheld], ['railway_a'])

    def test_two_structures_claiming_one_rail_way_still_clash(self):
        kept, withheld = CFE.proposal_claims([proposal('structure_a', member(11, BORE)),
                                              proposal('structure_b', member(11, BORE))])
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(withheld), 1)

    def test_the_withheld_report_lists_only_unshared_refs(self):
        tunnel = proposal('structure_x', member(11, BORE),
                          {'structure': record([way(8, [(20, 70), (40, 70)], highway='footway',
                                                    bridge='yes', layer='1')], 8)})
        kept, withheld = CFE.proposal_claims([tunnel, railway_group('railway_x', '11', '8')])
        self.assertEqual([w['refs'] for w in withheld], [['w8']])

    def test_a_group_that_owns_the_way_still_withholds_the_railway(self):
        group = {'kind': 'group', 'id': 'g', 'refs': ['11', '12', '13']}
        tunnel = proposal('structure_s1', member(11, BORE))
        kept, withheld = CFE.proposal_claims([group, tunnel, railway_group('railway_r', '11')])
        self.assertEqual([i['id'] for i in kept], ['g'])
        self.assertEqual({w['id'] for w in withheld}, {'structure_s1', 'railway_r'})

    def test_a_split_out_rail_member_shares_nothing(self):
        row = {'id': 'm11', **member(11, BORE)}
        split = {**proposal('structure_s', row), 'split': [{'member': 'm11'}]}
        self.assertEqual(FK.rail_span_refs(split), set())
        self.assertEqual(FK.rail_span_refs(proposal('structure_s', row)), {'w11'})

    def test_a_landed_railway_is_not_a_regroup_conflict_for_a_rail_span(self):
        tunnel = {**proposal('structure_44_m20_1', member(11, BORE)), 'claims': ['w11']}
        with JournalWorld() as jw:
            jw.build('railway_44_m20', 'feature', {(19, 18, 50): 'minecraft:stone'}, cell=(0, 0),
                     meta=gap_meta('tunnel', [END_A, END_B]))
            jw.build('house_a', 'feature', {(5, 18, 5): 'minecraft:stone'}, cell=(0, 0))
            for other, expect in (('railway_44_m20', []), ('house_a', ['house_a'])):
                with mock.patch.object(CFE, 'plan_ref_sources',
                                       return_value={other: ({'w11'}, 'spec')}):
                    got = CFE.landed_members(jw.reg, [(tunnel, 'structure_44_m20_1')])
                self.assertEqual([r['feature'] for r in got['structure_44_m20_1']], expect, other)


class LandedAbutments(unittest.TestCase):
    def land(self, jw, *metas):
        for i, meta in enumerate(metas):
            jw.build(f'railway_{i}', 'feature', {(19 + i, 18, 50): 'minecraft:stone'}, cell=(0, 0), meta=meta)

    def test_both_ends_in_one_landed_line_give_two_abutments_naming_it(self):
        with JournalWorld() as jw:
            self.land(jw, gap_meta('bridge', [END_A, END_B], source='span-1'))
            rows = S.landed_abutments(member(), jw.reg)
        self.assertEqual([r['feature'] for r in rows], ['railway_0', 'railway_0'])
        self.assertEqual([r['ends'][0]['at'] for r in rows], [END_A['at'], END_B['at']])
        self.assertEqual({r['line_id'] for r in rows}, {'line-one'})
        self.assertEqual({r['source'] for r in rows}, {'span-1'})

    def test_one_end_in_each_of_two_landed_lines_names_each(self):
        with JournalWorld() as jw:
            self.land(jw, gap_meta('bridge', [END_A], source='span-1'),
                      gap_meta('bridge', [END_B], source='span-1'))
            rows = S.landed_abutments(member(), jw.reg)
        self.assertEqual([r['feature'] for r in rows], ['railway_0', 'railway_1'])

    def test_a_tunnel_gap_without_a_source_matches_a_tunnel_member(self):
        west = {'track_index': 0, 'at': [20, 50], 'level': 14, 'direction': 'east'}
        east = {'track_index': 0, 'at': [60, 50], 'level': 14, 'direction': 'west'}
        with JournalWorld() as jw:
            self.land(jw, gap_meta('tunnel', [west, east]))
            rows = S.landed_abutments(member(11, BORE), jw.reg)
        self.assertEqual([r['ends'][0]['direction'] for r in rows], ['east', 'west'])
        self.assertEqual({r['source'] for r in rows}, {''})

    def test_the_nearest_track_wins_and_a_tie_refuses(self):
        near = {'track_index': 1, 'at': [20, 52], 'level': 14, 'direction': 'east'}
        east = {'track_index': 1, 'at': [60, 52], 'level': 14, 'direction': 'west'}
        west0 = {'track_index': 0, 'at': [20, 50], 'level': 14, 'direction': 'east'}
        east0 = {'track_index': 0, 'at': [60, 50], 'level': 14, 'direction': 'west'}
        with JournalWorld() as jw:
            self.land(jw, gap_meta('tunnel', [west0, east0]), gap_meta('tunnel', [near, east]))
            rows = S.landed_abutments(member(11, BORE), jw.reg)
            self.assertEqual({r['ends'][0]['track_index'] for r in rows}, {0})
        tie_a = {'track_index': 1, 'at': [20, 52], 'level': 14, 'direction': 'east'}
        tie_b = {'track_index': 2, 'at': [20, 48], 'level': 14, 'direction': 'east'}
        with JournalWorld() as jw:
            self.land(jw, gap_meta('tunnel', [tie_a, east0]), gap_meta('tunnel', [tie_b, east0]))
            self.assertIsNone(S.landed_abutments(member(11, BORE), jw.reg))

    def test_ends_on_two_different_tracks_are_never_paired(self):
        west0 = {'track_index': 0, 'at': [20, 50], 'level': 14, 'direction': 'east'}
        east1 = {'track_index': 1, 'at': [60, 52], 'level': 14, 'direction': 'west'}
        with JournalWorld() as jw:
            self.land(jw, gap_meta('tunnel', [west0, east1]))
            self.assertIsNone(S.landed_abutments(member(11, BORE), jw.reg))

    def test_a_gap_with_four_ends_on_two_tracks_takes_only_the_nearest_track(self):
        ends = [{'track_index': t, 'at': [x, 50 + 4 * t], 'level': 14, 'direction': d}
                for t in (0, 1) for x, d in ((20, 'east'), (60, 'west'))]
        with JournalWorld() as jw:
            self.land(jw, gap_meta('tunnel', ends))
            rows = S.landed_abutments(member(11, BORE), jw.reg)
        self.assertEqual({r['ends'][0]['track_index'] for r in rows}, {0})

    def test_refuses_without_a_landed_line_or_with_the_wrong_kind_or_place(self):
        with JournalWorld() as jw:
            self.assertIsNone(S.landed_abutments(member(), jw.reg))
            self.land(jw, gap_meta('tunnel', [END_A, END_B]))  # a tunnel gap for a bridge member
            self.assertIsNone(S.landed_abutments(member(), jw.reg))
        far = {**END_B, 'at': [90, 50]}
        with JournalWorld() as jw:
            self.land(jw, gap_meta('bridge', [END_A, far]))
            self.assertIsNone(S.landed_abutments(member(), jw.reg))
        with JournalWorld() as jw:
            self.assertIsNone(S.landed_abutments({'structure': record(
                [way(7, [(20, 50), (30, 50)], highway='primary', bridge='yes', layer='1')], 7)}, jw.reg))

    def test_the_candidate_writer_reads_the_landed_lines_and_the_spec_loads(self):
        candidate = {'kind': 'structure', 'name': S.structure_name((0, 0), 1), 'cell': [0, 0], 'n': 1,
                     'members': [member(1)], 'evidence': {'osm': {}, 'frames': []}}
        with JournalWorld() as jw, tempfile.TemporaryDirectory() as tmp:
            self.land(jw, gap_meta('bridge', [END_A, END_B], source='span-1'))
            path = S.write_candidate_spec(candidate, Path(tmp), ground(), reg=jw.reg)
            spec = S.load_spec(path)
            for row in spec['members'][0]['abutments']:  # the readiness check accepts what was derived
                CF.require_ready({'kind': 'bridge', 'abutments': [row, row]}, jw.reg)
        self.assertEqual([a['feature'] for a in spec['members'][0]['abutments']], ['railway_0'] * 2)

    def test_the_candidate_writer_refuses_clearly_when_no_line_matches(self):
        candidate = {'kind': 'structure', 'name': S.structure_name((0, 0), 1), 'cell': [0, 0], 'n': 1,
                     'members': [member(1)], 'evidence': {'osm': {}, 'frames': []}}
        with JournalWorld() as jw, tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, 'land the line feature first'):
                S.write_candidate_spec(candidate, Path(tmp), ground(), reg=jw.reg)
            self.assertEqual(list(Path(tmp).rglob('*.json')), [])

    def test_explicit_abutments_still_win_over_the_journal(self):
        candidate = {'kind': 'structure', 'name': S.structure_name((0, 0), 1), 'cell': [0, 0], 'n': 1,
                     'members': [member(1)], 'evidence': {'osm': {}, 'frames': []}}
        explicit = {candidate['members'][0]['structure']['id']: [
            {'feature': 'railway_a', 'line_id': 'line-one', 'source': 'span-1', 'ends': [dict(END_A)]},
            {'feature': 'railway_b', 'line_id': 'line-one', 'source': 'span-1', 'ends': [dict(END_B)]}]}
        with JournalWorld() as jw, tempfile.TemporaryDirectory() as tmp:
            path = S.write_candidate_spec(candidate, Path(tmp), ground(), abutments=explicit, reg=jw.reg)
            spec = S.load_spec(path)
        self.assertEqual([a['feature'] for a in spec['members'][0]['abutments']], ['railway_a', 'railway_b'])


if __name__ == '__main__':
    unittest.main()
