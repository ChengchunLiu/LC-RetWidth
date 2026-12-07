"""Frozen molecular inputs and method encodings for the parent-compound holdout."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from torch.utils.data import DataLoader, Dataset
from torch_geometric.data import Batch, Data

from colgeognn import DESCRIPTORS

HERE = Path(__file__).resolve().parent
ATOM_NAMES = ('atomic_num', 'chiral_tag', 'degree', 'explicit_valence', 'formal_charge',
              'hybridization', 'implicit_valence', 'is_aromatic', 'total_numHs')
BOND_NAMES = ('bond_dir', 'bond_type', 'is_in_ring')


def normalized(values, medians, scales):
    values = np.where(np.isfinite(values), values, medians)
    return np.clip((values - medians) / scales, -10, 10).astype(np.float32)


def to_tensors(atoms, bonds, edge_index, angles, angle_index):
    # The five legacy angle channels were masked to zero in the six-descriptor model.
    angle_features = np.zeros((len(angles), 6), dtype=np.float32)
    angle_features[:, 0] = angles
    return (
        Data(x=torch.from_numpy(atoms).long(), edge_attr=torch.from_numpy(bonds).float(),
             edge_index=torch.from_numpy(edge_index.T.copy()).long(), num_nodes=len(atoms)),
        Data(edge_index=torch.from_numpy(angle_index.T.copy()).long(),
             edge_attr=torch.from_numpy(angle_features), num_nodes=len(bonds)),
    )


class Library:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        inputs = self.data_dir / '03_model_inputs'
        self.state = json.loads((HERE / 'preprocessing.json').read_text())
        self.medians = np.array(self.state['descriptor_median'])
        self.scales = np.array(self.state['descriptor_safe_iqr'])
        molecules = pd.read_csv(inputs / 'molecular_descriptors.csv', float_precision='round_trip')
        self.structures = dict(zip(molecules.compound, molecules.canonical_model_structure))
        descriptors = normalized(molecules[list(DESCRIPTORS)].to_numpy(), self.medians, self.scales)
        self.descriptors = {s: torch.from_numpy(values).reshape(1, -1)
                            for s, values in zip(molecules.canonical_model_structure, descriptors)}
        self.graphs = {}
        with np.load(HERE / 'molecular_graphs.npz', allow_pickle=False) as cache:
            arrays = {k: cache[k] for k in cache.files}
        for i, structure in enumerate(arrays['smiles'].tolist()):
            a = slice(*arrays['atoms_offsets'][i:i+2])
            b = slice(*arrays['bonds_offsets'][i:i+2])
            c = slice(*arrays['angles_offsets'][i:i+2])
            self.graphs[structure] = to_tensors(arrays['atoms'][a], arrays['bonds'][b],
                arrays['bond_index'][b], arrays['angles'][c], arrays['angle_index'][c])
        if set(self.graphs) != set(molecules.canonical_model_structure):
            raise ValueError('Structure table does not align with the archived conformers')
        self.methods = pd.read_csv(inputs / 'zero_shot_method_vectors.csv', float_precision='round_trip')
        columns = list(self.methods.columns)
        method_features = self.methods[columns[5:]].to_numpy(dtype=np.float32)
        if method_features.shape != (40, 74):
            raise ValueError('Expected 59 gradient, two operating and 13 column features')
        padded = np.pad(method_features, ((0, 0), (0, 25)))
        self.conditions = {m: torch.from_numpy(v).reshape(1, -1)
                           for m, v in zip(self.methods.method, padded)}

    def prepare_smiles(self, smiles):
        """Use the cached conformer when possible, otherwise calculate a new graph."""
        if smiles in self.graphs:
            return smiles
        from rdkit import Chem
        from rdkit.Chem import Descriptors
        from conformer import smiles_to_3d_mol, mol_to_geognn_graph_data_mmff3d

        mol = Chem.MolFromSmiles(smiles)
        if mol is None or mol.GetNumAtoms() == 0:
            raise ValueError(f'Invalid SMILES: {smiles!r}')
        canonical = Chem.MolToSmiles(mol, isomericSmiles=True)
        if canonical in self.graphs:
            return canonical
        mol3d = smiles_to_3d_mol(canonical, max_confs=10, seed=388)
        if mol3d is None or mol3d.GetNumConformers() == 0:
            raise ValueError('Unable to embed a molecular conformer')
        graph = mol_to_geognn_graph_data_mmff3d(mol3d, list(ATOM_NAMES), list(BOND_NAMES))
        if graph is None:
            raise ValueError('Unsupported molecule for graph generation')
        self.graphs[canonical] = to_tensors(
            np.column_stack([graph[k] for k in ATOM_NAMES]),
            np.column_stack([graph[k] for k in (*BOND_NAMES, 'bond_length')]).astype('float32'),
            graph['edges'], graph['bond_angle'], graph['BondAngleGraph_edges'])
        raw = np.asarray([getattr(Descriptors, name)(mol) for name in DESCRIPTORS], dtype='float32')
        self.descriptors[canonical] = torch.from_numpy(normalized(raw, self.medians, self.scales)).view(1, 6)
        return canonical

    def query(self, structure, method):
        if method not in self.conditions:
            raise ValueError(f'Unknown method identifier: {method}. See zero_shot_method_vectors.csv.')
        atoms, angles = self.graphs[structure]
        # Attach record-specific inputs to a new Data object, keeping the shared graph immutable.
        a = Data(x=atoms.x, edge_attr=atoms.edge_attr, edge_index=atoms.edge_index,
                 num_nodes=atoms.num_nodes, gradient=self.conditions[method],
                 descriptor=self.descriptors[structure])
        return a, angles

    def measurements(self, split):
        file = self.data_dir / '01_acquisition/accepted_peaks.csv'
        table = pd.read_csv(file, float_precision='round_trip').sort_values('row_id')
        return table.loc[table.split.eq(split)].reset_index(drop=True)


class Measurements(Dataset):
    def __init__(self, library, table, endpoint=None):
        self.library = library
        self.requests = list(zip(table.canonical_model_structure, table.method))
        self.target = (torch.tensor(table[endpoint + '_min'].to_numpy(), dtype=torch.float32)
                       if endpoint else None)

    def __len__(self):
        return len(self.requests)

    def __getitem__(self, idx):
        a, b = self.library.query(*self.requests[idx])
        if self.target is not None:
            a.y = self.target[idx].reshape(1)
        return a, b


def collate(rows):
    a, b = zip(*rows)
    return Batch.from_data_list(a), Batch.from_data_list(b)


def loader(library, table, endpoint=None, shuffle=False, seed=388):
    return DataLoader(Measurements(library, table, endpoint), batch_size=128,
                      shuffle=shuffle, generator=torch.Generator().manual_seed(seed),
                      collate_fn=collate, num_workers=0)
