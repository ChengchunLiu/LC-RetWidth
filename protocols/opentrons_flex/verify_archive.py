"""Verify the two archived Flex jobs and 49 LC pools without an instrument."""
from __future__ import annotations

import csv
import hashlib
import json
import sys
import tempfile
from collections import Counter, defaultdict
from decimal import Decimal
from itertools import combinations
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'compound_rearray'))
import protocol_generator


def rows(path):
    with path.open(encoding='utf-8-sig', newline='') as handle:
        return list(csv.DictReader(handle))


def verify_integrity():
    for line in (ROOT / 'SHA256SUMS.txt').read_text().splitlines():
        digest, name = line.split('  ', 1)
        if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f'Checksum mismatch: {name}')
    for r in rows(ROOT / 'PROVENANCE.csv'):
        assert hashlib.sha256((ROOT / r['release_path']).read_bytes()).hexdigest() == r['release_sha256']


def verified_actions():
    archive = ROOT / 'execution'
    index = json.loads((archive / 'run_index.json').read_bytes())
    assert [r['load_round'] for r in index['runs']] == [1, 2]
    initial = index['job01_initial_run']
    original = protocol_generator.read_embedded_payload(archive / initial['historical_protocol'])
    first = original['run_plan']['actions'][0]
    assert first['action_id'] == initial['action_id'] == 'J01-T001'
    actions = {first['action_id']: (initial['run_id'], first)}
    source_def, target_def = protocol_generator._default_labware_paths()
    with tempfile.TemporaryDirectory() as temp:
        for run in index['runs']:
            protocol = archive / run['protocol']
            assert hashlib.sha256(protocol.read_bytes()).hexdigest() == run['protocol_sha256']
            job = json.loads((archive / 'jobs' / (protocol.stem + '.json')).read_bytes())
            assert job == protocol_generator.read_embedded_payload(protocol)['run_plan']
            summary = json.loads((archive / run['completion_evidence']).read_bytes())
            assert summary['run_id'] == run['run_id'] and summary['status'] == 'SUCCEEDED'
            regenerated = Path(temp) / protocol.name
            protocol_generator.generate_protocol(job, regenerated, source_definition_path=source_def, target_definition_path=target_def)
            assert regenerated.read_bytes() == protocol.read_bytes(), protocol.name
            for act in job['actions']:
                key = act['action_id']
                assert key not in actions
                actions[key] = (run['run_id'], act)
    return actions


def verify_transfers(actions):
    data = ROOT / 'data'
    events = rows(data / 'actual_strip_actions.csv')
    assert Counter(r['Load_Round'] for r in events) == {'1': 35, '2': 35}
    assert len({r['Action_ID'] for r in events}) == len(events)
    by_source = {}
    for r in events:
        run_id, act = actions[r['Action_ID']]
        assert run_id == r['Run_ID']
        assert float(r['Volume_Per_Channel_uL']) == float(act['volume_ul']) == 50
        assert (r['Action_ID'] == 'J01-T001') == (r['Completion_Evidence'] == 'DISPENSE_AND_BLOWOUT_CONFIRMED_BEFORE_DROP_TIP_FAILURE')
        for column, key in [('Source_Slot','source_slot'),('Protocol_Source_Label','source_plate'),
                            ('Source_Column','source_column'),('Target_Plate','target_plate'),
                            ('Target_Column','target_column'),('Tiprack_Slot','tiprack_slot'),('Tip_Column','tip_column')]:
            assert r[column] == act[key], (r['Action_ID'],key)
        k = (r['Source_Plate'], r['Source_Column'])
        assert k not in by_source
        by_source[k] = r
    mapping = rows(data / 'final/compound_final_mapping.csv')
    assert len(mapping) == len({(r['Source_Plate'], r['Source_Well']) for r in mapping}) == 490
    assert Counter(r['Load_Round'] for r in mapping) == {'1': 266, '2': 224}
    delivered = {}
    used_actions = set()
    for r in mapping:
        event = by_source[(r['Source_Plate'],r['Source_Column'])]
        assert r['Load_Round'] == event['Load_Round']
        assert r['Source_Row'] == r['Target_Row']
        assert r['Source_Well'] == r['Source_Row'] + event['Source_Column']
        assert r['Target_Plate'] == event['Target_Plate'] == 'DIRECTPOOL 0001'
        assert r['Target_Well'] == r['Source_Row'] + event['Target_Column']
        assert float(r['Transfer_Volume_uL']) == 50
        assert r['Compound_ID'] not in delivered
        delivered[r['Compound_ID']] = r
        used_actions.add(event['Action_ID'])
    assert used_actions == {r['Action_ID'] for r in events}
    linked = rows(data / 'lc_acquisition_crosswalk.csv')
    assert len(linked) == len(delivered) == len({r['compound_id'] for r in linked}) == 490
    pool_counts = Counter(r['lc_well'] for r in linked)
    assert len(pool_counts) == 49 and set(pool_counts.values()) == {10}
    assay = {}
    for r in linked:
        m = delivered[r['compound_id']]
        assert (r['source_plate'],r['source_well']) == (m['Source_Plate'],m['Source_Well'])
        assert (r['destination_stock_plate'],r['destination_stock_well']) == (m['Target_Plate'],m['Target_Well'])
        assert r['lc_well'] == m['Target_Row'] + str(int(m['Target_Column']))
        if int(r['accepted_paired_peaks']):
            assay[r['compound_id']] = (r['lc_well'],int(r['accepted_paired_peaks']))
    assert len(assay) == 441 and sum(v[1] for v in assay.values()) == 6659
    register = ROOT.parent.parent / 'data/02_dataset/measured_parent_register.csv'
    if register.is_file():
        measured = {r['compound']:(r['well'],int(r['C18_records'])+int(r['T3_records'])) for r in rows(register)}
        assert measured == assay
    return delivered, linked


def verify_masses(delivered, linked):
    data = ROOT / 'data'
    by_well = defaultdict(list)
    for entry in delivered.values():
        by_well[entry['Target_Well']].append(Decimal(entry['Primary_mz']))
    qc = rows(data / 'final/pool_qc.csv')
    assert len(qc) == len(by_well) == len({r['Target_Well'] for r in qc}) == 49
    for row in qc:
        gaps = [abs(a-b) for a,b in combinations(by_well[row['Target_Well']],2)]
        assert len(gaps) == 45 and min(gaps) == Decimal(row['Minimum_Gap_Da'])
        assert sum(x < Decimal('1.000') for x in gaps) == int(row['Conflict_Pair_Count'])
    ions = rows(data / 'assay_parent_ions.csv')
    assert len(ions) == len(delivered) == len({r['compound_id'] for r in ions})
    assert {(r['compound_id'],r['lc_well']) for r in ions} == {(r['compound_id'],r['lc_well']) for r in linked}
    groups = defaultdict(list)
    for row in ions:
        groups[row['lc_well']].append(row)
    gaps_by_well = {}
    for well, members in groups.items():
        assert len({r['parent_formula'] for r in members}) == 10
        values = [Decimal(r['calculated_parent_M_plus_H_mz']) for r in members]
        gaps_by_well[well] = [abs(a-b) for a,b in combinations(values,2)]
    close = [(well,gap) for well,gaps in gaps_by_well.items() for gap in gaps if gap < Decimal('1')]
    assert sum(len(gaps) for gaps in gaps_by_well.values()) == 2205
    assert len(close) == 11 and len({well for well,gap in close}) == 10
    assert min(gap for well,gap in close).quantize(Decimal('0.001')) == Decimal('0.022')


if __name__ == '__main__':
    verify_integrity()
    delivered, linked = verify_transfers(verified_actions())
    verify_masses(delivered,linked)
    print('Verified two completed protocols, 49 pools, 490 standards and 6,659 accepted measurements.')
