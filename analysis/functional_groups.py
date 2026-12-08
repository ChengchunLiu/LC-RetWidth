#!/usr/bin/env python3
"""Recalculate Figure 2a and Table S4 from the archived parent SMILES and SMARTS."""

import argparse
from collections import Counter
from math import isclose
from pathlib import Path

from rdkit import Chem

from benchmark import DEFAULT_DATA, read_table, write_csv


DATASET = '02_dataset'


def classify(data):
    with read_table(data, f'{DATASET}/functional_groups.csv') as rows:
        rules = list(rows)
    patterns = {}
    for rule in rules:
        name = rule['functional_group']
        query = Chem.MolFromSmarts(rule['SMARTS'])
        if query is None or name in patterns:
            raise ValueError(f'Invalid or duplicated SMARTS rule for {name}.')
        patterns[name] = query

    with read_table(data, '01_acquisition/accepted_peaks.csv') as rows:
        peak_counts = Counter(row['parent'] for row in rows)
    compounds = {name: set() for name in patterns}
    multiplicity = Counter()
    seen = set()
    with read_table(data, f'{DATASET}/measured_parent_register.csv') as rows:
        for row in rows:
            parent = row['canonical_parent_SMILES']
            mol = Chem.MolFromSmiles(parent)
            if mol is None or parent in seen or parent not in peak_counts:
                raise ValueError(f'Invalid, duplicated or unmeasured parent for {row["compound"]}.')
            seen.add(parent)
            matches = 0
            for rule in rules:
                name = rule['functional_group']
                present = mol.HasSubstructMatch(patterns[name])
                if row[rule['flag_column']] != str(present):
                    raise ValueError(f'Membership mismatch for {row["compound"]}: {name}.')
                if present:
                    compounds[name].add(parent)
                    matches += 1
            if matches != int(row['number_of_selected_groups']):
                raise ValueError(f'Unexpected number of groups for {row["compound"]}.')
            multiplicity[matches] += 1
    if set(peak_counts) != seen:
        raise ValueError('The peak table and the register contain different parents.')

    parents = len(seen)
    memberships = sum(len(members) for members in compounds.values())
    groups = []
    for rule in rules:
        name = rule['functional_group']
        members = compounds[name]
        n = len(members)
        records = sum(peak_counts[p] for p in members)
        pct = 100 * n / parents
        if (n != int(rule['compounds']) or records != int(rule['paired_records_with_group'])
                or not isclose(pct, float(rule['compound_pct']), abs_tol=1e-6)):
            raise ValueError(f'Distribution mismatch for {name}.')
        groups.append(dict(functional_group=name, SMARTS=rule['SMARTS'], parents=n,
                           parent_pct=round(pct, 6), membership_pct=round(100*n/memberships, 6),
                           accepted_peak_records=records))
    groups.sort(key=lambda group: (-group['parents'], group['functional_group']))

    # Each parent can contribute to several groups. The Other label uses a union,
    # and its pie area uses the sum of memberships in the seven pooled groups.
    names = [group['functional_group'] for group in groups]
    plotted = [(name, [name]) for name in names[:10]] + [('Other groups', names[10:])]
    pie = []
    with read_table(data, f'{DATASET}/pie_denominators.csv') as rows:
        reference = {row['slice']: row for row in rows}
    if set(reference) != {label for label, _ in plotted}:
        raise ValueError('Pie slice names differ from the archive.')
    for label, parts in plotted:
        members = set().union(*(compounds[name] for name in parts))
        count = sum(len(compounds[name]) for name in parts)
        ref = reference[label]
        if (len(members) != int(ref['unique_compounds']) or count != int(ref['compound_group_memberships'])
                or not isclose(100*len(members)/parents, float(ref['pct_of_441_compounds']), abs_tol=1e-6)
                or not isclose(100*count/memberships, float(ref['pct_of_all_memberships']), abs_tol=1e-6)):
            raise ValueError(f'Pie denominator mismatch for {label}.')
        pie.append(dict(slice=label, unique_parents=len(members), parent_pct=round(100*len(members)/parents, 6),
                        memberships=count, membership_pct=round(100*count/memberships, 6)))
    counts = [dict(groups_per_parent=k, parents=multiplicity[k], parent_pct=round(100*multiplicity[k]/parents, 6))
              for k in range(max(multiplicity) + 1)]
    return {'groups': groups, 'pie': pie, 'multiplicity': counts}


def render_pie(rows, path):
    """Write the Figure 2a panel using the verified, grouped membership counts."""
    from math import cos, radians, sin

    import matplotlib
    matplotlib.use('Agg')
    from matplotlib import pyplot as plt
    from matplotlib.patches import Wedge

    colors = ['#a7c7e7', '#e5b5c6', '#bba9df', '#fbd9c9', '#abcad4', '#d8b5e9',
              '#f4a7ae', '#a6d0c6', '#a8d8f0', '#f8d4e5', '#dadde3']
    outlines = ['#5878a6', '#ad6c8a', '#8f7cb8', '#cd9282', '#729cae', '#ae88ba',
                '#c77d8c', '#7da69e', '#739fbd', '#c7829b', '#9ba8bc']
    # Match the four internal labels in the manuscript and put the seven smaller
    # labels on separate lines to the right of the corresponding sector.
    inside = [(0.07, 0.63), (-0.59, 0.06), (-0.37, -0.58), (0.16, -0.63)]
    style = {'svg.fonttype': 'none', 'svg.hashsalt': 'LC-RetWidth-fig2a',
             'font.family': 'sans-serif', 'font.sans-serif': ['Arial', 'DejaVu Sans']}
    with plt.rc_context(style):
        fig, ax = plt.subplots(figsize=(4.75, 3.65))
        fig.subplots_adjust(left=0.015, right=0.985, bottom=0.015, top=0.985)
        counts = [row['memberships'] for row in rows]
        wedges, _ = ax.pie(counts, startangle=26, colors=colors, explode=[0.05] + [0] * 10,
                           wedgeprops={'edgecolor': 'white', 'linewidth': 0.75})
        for i, (wedge, row) in enumerate(zip(wedges, rows)):
            name = row['slice']
            wedge.set_gid('slice-' + name.replace(' ', '-'))
            ax.add_patch(Wedge(wedge.center, wedge.r, wedge.theta1 + 0.18, wedge.theta2 - 0.18,
                               width=0.022, facecolor=outlines[i], edgecolor='none'))
            label = name
            if i < len(inside):
                x, y = inside[i]
                align = 'center'
                if name == 'Organic halide':
                    label = 'Organic\nhalide'
            else:
                x, y = 1.10, -0.82 + (i - len(inside)) * 0.249
                align = 'left'
                angle = radians((wedge.theta1 + wedge.theta2) / 2)
                ax.plot([cos(angle), x - 0.07, x - 0.02],
                        [sin(angle), y - 0.035, y - 0.035], color=outlines[i], linewidth=0.65)
            ax.text(x, y, label, fontsize=9, ha=align, va='top', weight='bold', color='#29334c')
            count_offset = 0.20 if '\n' in label else 0.12
            ax.text(x, y - count_offset, f"{row['unique_parents']} ({row['parent_pct']:.1f}%)",
                    fontsize=8.3, ha=align, va='top', color='#29334c')
        ax.set(xlim=(-1.09, 1.86), ylim=(-1.10, 1.16), aspect='equal')
        ax.set_axis_off()
        ax.text(-1.06, 1.12, 'a', fontsize=10, weight='bold', color='black')
        fig.savefig(path, format='svg', metadata={'Title': 'Functional groups in LC-RetWidth', 'Date': None})
        plt.close(fig)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, default=DEFAULT_DATA, help='Data S1 directory or ZIP archive')
    parser.add_argument('--view', choices=('groups', 'pie', 'multiplicity'), default='groups',
                        help='CSV to print after verifying all three distributions')
    parser.add_argument('--include-zero', action='store_true', help='include unmatched SMARTS in the groups table')
    parser.add_argument('--figure', type=Path, metavar='FILE.svg', help='also write the Figure 2a pie (requires matplotlib)')
    args = parser.parse_args()
    if args.include_zero and args.view != 'groups':
        parser.error('--include-zero applies to the groups table')
    result = classify(args.data)
    if args.figure is not None:
        render_pie(result['pie'], args.figure)
    rows = result[args.view]
    if args.view == 'groups' and not args.include_zero:
        rows = [row for row in rows if row['parents'] > 0]
    write_csv(rows)
