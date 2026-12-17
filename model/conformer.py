# Portions adapted from PaddleHelix pahelix/utils/compound_tools.py.
# Copyright (c) 2021 PaddlePaddle Authors. All Rights Reserved.
# Licensed under the Apache License, Version 2.0. See LICENSES/PaddleHelix-Apache-2.0.txt.
# LC-RetWidth adapts the graph construction and conformer handling for its models.

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import numpy as np
from rdkit import Chem
from rdkit.Chem import AllChem

from atom_features import ATOM_VOCAB_DICT, BOND_VOCAB_DICT, safe_index


class CompoundKit:
    atom_vocab_dict = ATOM_VOCAB_DICT
    bond_vocab_dict = BOND_VOCAB_DICT
    period_table = Chem.GetPeriodicTable()

    @staticmethod
    def get_atom_value(atom, name):
        if name == "atomic_num":
            return atom.GetAtomicNum()
        if name == "chiral_tag":
            return atom.GetChiralTag()
        if name == "degree":
            return atom.GetDegree()
        if name == "explicit_valence":
            return atom.GetExplicitValence()
        if name == "formal_charge":
            return atom.GetFormalCharge()
        if name == "hybridization":
            return atom.GetHybridization()
        if name == "implicit_valence":
            return atom.GetImplicitValence()
        if name == "is_aromatic":
            return int(atom.GetIsAromatic())
        if name == "mass":
            return int(atom.GetMass())
        if name == "total_numHs":
            return atom.GetTotalNumHs()
        if name == "num_radical_e":
            return atom.GetNumRadicalElectrons()
        if name == "atom_is_in_ring":
            return int(atom.IsInRing())
        if name == "valence_out_shell":
            return CompoundKit.period_table.GetNOuterElecs(atom.GetAtomicNum())
        raise ValueError(name)

    @staticmethod
    def get_atom_feature_id(atom, name):
        return safe_index(CompoundKit.atom_vocab_dict[name], CompoundKit.get_atom_value(atom, name))

    @staticmethod
    def get_bond_value(bond, name):
        if name == "bond_dir":
            return bond.GetBondDir()
        if name == "bond_type":
            return bond.GetBondType()
        if name == "is_in_ring":
            return int(bond.IsInRing())
        if name == "is_conjugated":
            return int(bond.GetIsConjugated())
        if name == "bond_stereo":
            return bond.GetStereo()
        raise ValueError(name)

    @staticmethod
    def get_bond_feature_id(bond, name):
        return safe_index(CompoundKit.bond_vocab_dict[name], CompoundKit.get_bond_value(bond, name))

    @staticmethod
    def get_bond_feature_size(name):
        return len(CompoundKit.bond_vocab_dict[name])


class Compound3DKit:
    @staticmethod
    def get_atom_poses(mol, conf):
        atom_poses = []
        for i, atom in enumerate(mol.GetAtoms()):
            if atom.GetAtomicNum() == 0:
                return [[0.0, 0.0, 0.0]] * mol.GetNumAtoms()
            pos = conf.GetAtomPosition(i)
            atom_poses.append([pos.x, pos.y, pos.z])
        return atom_poses

    @staticmethod
    def get_mmff_atom_poses(mol):
        conf = mol.GetConformer()
        return mol, Compound3DKit.get_atom_poses(mol, conf)

    @staticmethod
    def get_2d_atom_poses(mol):
        AllChem.Compute2DCoords(mol)
        conf = mol.GetConformer()
        return Compound3DKit.get_atom_poses(mol, conf)

    @staticmethod
    def get_bond_lengths(edges, atom_poses):
        atom_poses = np.asarray(atom_poses, dtype=np.float32)
        return np.asarray(
            [np.linalg.norm(atom_poses[j] - atom_poses[i]) for i, j in edges],
            dtype=np.float32,
        )

    @staticmethod
    def get_superedge_angles(edges, atom_poses, dir_type="HT"):
        atom_poses = np.asarray(atom_poses, dtype=np.float32)

        def get_vec(edge):
            return atom_poses[edge[1]] - atom_poses[edge[0]]

        def get_angle(vec1, vec2):
            norm1 = np.linalg.norm(vec1)
            norm2 = np.linalg.norm(vec2)
            if norm1 == 0 or norm2 == 0:
                return 0.0
            vec1 = vec1 / (norm1 + 1e-5)
            vec2 = vec2 / (norm2 + 1e-5)
            dot = np.clip(np.dot(vec1, vec2), -1.0, 1.0)
            return float(np.arccos(dot))

        edges = np.asarray(edges, dtype=np.int64)
        edge_indices = np.arange(len(edges))
        super_edges, bond_angles = [], []

        for tar_edge_i, tar_edge in enumerate(edges):
            if dir_type == "HT":
                src_edge_indices = edge_indices[edges[:, 1] == tar_edge[0]]
            elif dir_type == "HH":
                src_edge_indices = edge_indices[edges[:, 1] == tar_edge[1]]
            else:
                raise ValueError(dir_type)

            for src_edge_i in src_edge_indices:
                if src_edge_i == tar_edge_i:
                    continue
                src_edge = edges[src_edge_i]
                super_edges.append([src_edge_i, tar_edge_i])
                bond_angles.append(get_angle(get_vec(src_edge), get_vec(tar_edge)))

        if not super_edges:
            return np.zeros((0, 2), dtype=np.int64), np.zeros((0,), dtype=np.float32)
        return np.asarray(super_edges, dtype=np.int64), np.asarray(bond_angles, dtype=np.float32)


def mol_to_graph_data(mol, atom_id_names: List[str], bond_id_names: List[str]) -> Optional[Dict[str, np.ndarray]]:
    if mol is None or mol.GetNumAtoms() == 0:
        return None

    data: Dict[str, List] = {name: [] for name in atom_id_names + bond_id_names}
    data["mass"] = []
    data["edges"] = []

    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() == 0:
            return None
        for name in atom_id_names:
            data[name].append(CompoundKit.get_atom_feature_id(atom, name) + 1)
        data["mass"].append(CompoundKit.get_atom_value(atom, "mass") * 0.01)

    for bond in mol.GetBonds():
        i = bond.GetBeginAtomIdx()
        j = bond.GetEndAtomIdx()
        data["edges"] += [(i, j), (j, i)]
        for name in bond_id_names:
            data[name] += [CompoundKit.get_bond_feature_id(bond, name) + 1] * 2

    num_atoms = len(data[atom_id_names[0]])
    for i in range(num_atoms):
        data["edges"].append((i, i))
    for name in bond_id_names:
        self_loop_id = CompoundKit.get_bond_feature_size(name) + 2
        data[name] += [self_loop_id] * num_atoms

    out: Dict[str, np.ndarray] = {}
    for name in atom_id_names:
        out[name] = np.asarray(data[name], dtype=np.int64)
    for name in bond_id_names:
        out[name] = np.asarray(data[name], dtype=np.int64)
    out["mass"] = np.asarray(data["mass"], dtype=np.float32)
    out["edges"] = np.asarray(data["edges"], dtype=np.int64)
    return out


def mol_to_geognn_graph_data(mol, atom_poses, atom_id_names, bond_id_names, dir_type="HT"):
    data = mol_to_graph_data(mol, atom_id_names, bond_id_names)
    if data is None:
        return None
    data["atom_pos"] = np.asarray(atom_poses, dtype=np.float32)
    data["bond_length"] = Compound3DKit.get_bond_lengths(data["edges"], data["atom_pos"])
    ba_edges, bond_angles = Compound3DKit.get_superedge_angles(data["edges"], data["atom_pos"], dir_type=dir_type)
    data["BondAngleGraph_edges"] = ba_edges
    data["bond_angle"] = bond_angles
    return data


def mol_to_geognn_graph_data_mmff3d(mol, atom_id_names, bond_id_names):
    if mol.GetNumAtoms() <= 400:
        mol, atom_poses = Compound3DKit.get_mmff_atom_poses(mol)
    else:
        atom_poses = Compound3DKit.get_2d_atom_poses(mol)
    return mol_to_geognn_graph_data(mol, atom_poses, atom_id_names, bond_id_names, dir_type="HT")


def smiles_to_3d_mol(smiles: str, max_confs: int = 10, seed: int = 525):
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return None
    mol_h = Chem.AddHs(mol)
    params = AllChem.ETKDGv3()
    params.randomSeed = seed
    conf_ids = AllChem.EmbedMultipleConfs(mol_h, numConfs=max_confs, params=params)
    if len(conf_ids) == 0:
        return None
    try:
        AllChem.MMFFOptimizeMoleculeConfs(mol_h)
    except Exception:
        pass
    return Chem.RemoveHs(mol_h)
