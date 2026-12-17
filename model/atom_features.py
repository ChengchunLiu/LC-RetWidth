# Portions adapted from PaddleHelix pahelix/utils/compound_tools.py.
# Copyright (c) 2021 PaddlePaddle Authors. All Rights Reserved.
# Licensed under the Apache License, Version 2.0. See LICENSES/PaddleHelix-Apache-2.0.txt.
# LC-RetWidth uses a subset of the atom and bond feature vocabularies.

from __future__ import annotations

from rdkit.Chem import rdchem


def rdchem_enum_to_list(values):
    return [values[i] for i in range(len(values))]


def safe_index(alist, elem):
    try:
        return alist.index(elem)
    except ValueError:
        return len(alist) - 1


ATOM_VOCAB_DICT = {
    "atomic_num": list(range(1, 119)) + ["misc"],
    "chiral_tag": rdchem_enum_to_list(rdchem.ChiralType.values),
    "degree": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, "misc"],
    "explicit_valence": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, "misc"],
    "formal_charge": [-5, -4, -3, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, "misc"],
    "hybridization": rdchem_enum_to_list(rdchem.HybridizationType.values),
    "implicit_valence": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, "misc"],
    "is_aromatic": [0, 1],
    "total_numHs": [0, 1, 2, 3, 4, 5, 6, 7, 8, "misc"],
    "num_radical_e": [0, 1, 2, 3, 4, "misc"],
    "atom_is_in_ring": [0, 1],
    "valence_out_shell": [0, 1, 2, 3, 4, 5, 6, 7, 8, "misc"],
}

BOND_VOCAB_DICT = {
    "bond_dir": rdchem_enum_to_list(rdchem.BondDir.values),
    "bond_type": rdchem_enum_to_list(rdchem.BondType.values),
    "is_in_ring": [0, 1],
    "bond_stereo": rdchem_enum_to_list(rdchem.BondStereo.values),
    "is_conjugated": [0, 1],
}
