"""Condition-dependent graph regression of RT and full width at half maximum."""
import torch
from torch import nn
from torch.nn import functional as F
from torch_geometric.nn import global_add_pool
from layers import GINNodeEmbedding, GradientEncoder

DESCRIPTORS = ('MolWt', 'MolLogP', 'TPSA', 'NumRotatableBonds', 'NumHDonors', 'NumHAcceptors')
# Names of the six selected columns in the earlier 210-column descriptor tensor.
DESCRIPTOR_INDICES = (6, 123, 83, 118, 116, 115)
SEEDS = (388, 42, 2026, 73, 137, 271, 541, 811, 1237, 1879)
WIDTH = 128


def prediction_head(inputs, outputs):
    return nn.Sequential(
        nn.Linear(inputs, 256), nn.LayerNorm(256), nn.ReLU(), nn.Dropout(0.1),
        nn.Linear(256, 128), nn.ReLU(), nn.Linear(128, outputs),
    )


class GraphEncoder(nn.Module):
    def __init__(self, width_median):
        super().__init__()
        self.gnn_node = GINNodeEmbedding(
            num_layers=5, emb_dim=WIDTH, atom_feature_dims=[119, 9, 12, 14, 17, 9, 14, 2, 10],
            bond_feature_dims=[8, 23, 3], bond_float_names=['bond_length'],
            bond_angle_float_names=['bond_angle', 'TPSA', 'RASA', 'RPSA', 'MDEC', 'MATS'],
            drop_ratio=0.1, residual=False, JK='last',
        )
        self.gradient_encoder = GradientEncoder(99, WIDTH, WIDTH)
        self.register_buffer('median_min', torch.tensor(width_median, dtype=torch.float32))
        self.condition_initial = nn.Linear(WIDTH, WIDTH, bias=False)
        self.condition_layers = nn.ModuleList(nn.Linear(WIDTH, WIDTH, bias=False) for _ in range(5))
        # The original builders initialize this layer before replacing it for each endpoint.
        # This order reproduces the random weights of subsequent layers for a fixed seed.
        self.pred_head = prediction_head(256, 3)

    def encode(self, atoms, angles):
        n = self.gnn_node
        categorical, length = n.split_edge_features(atoms.edge_attr)
        condition = self.gradient_encoder(atoms.gradient)
        bond_batch = atoms.batch[atoms.edge_index[0]]
        atom = n.atom_encoder(atoms.x)
        bond = n.bond_encoder(categorical) + n.bond_float_encoder(length)
        bond = bond + self.condition_initial(condition)[bond_batch]
        for layer in range(5):
            delta = self.condition_layers[layer](condition)[bond_batch]
            atom = n.convs[layer](atom, atoms.edge_index, bond + delta)
            base = n.convs_bond_embedding[layer](categorical) + n.convs_bond_float[layer](length)
            angle = n.convs_angle_float[layer](angles.edge_attr)
            bond = n.convs_bond_angle[layer](base + delta, angles.edge_index, angle)
            if layer < 4:
                atom, bond = F.relu(atom), F.relu(bond)
            atom = F.dropout(atom, 0.1, training=self.training)
            bond = F.dropout(bond, 0.1, training=self.training)
        return torch.cat((global_add_pool(atom, atoms.batch), condition), dim=1)


class ColGeoGNN(nn.Module):
    def __init__(self, endpoint, median_width_min):
        super().__init__()
        if endpoint not in ('rt', 'fwhm'):
            raise ValueError('Expected rt or fwhm')
        self.endpoint = endpoint
        self.core = GraphEncoder(median_width_min)
        self.register_buffer('rd_indices', torch.tensor(DESCRIPTOR_INDICES, dtype=torch.long))
        self.register_buffer('angle_mask', torch.tensor([1, 0, 0, 0, 0, 0], dtype=torch.float32))
        if endpoint == 'rt':
            self.desc = nn.Sequential(nn.Linear(6, 64), nn.ReLU(), nn.Dropout(0.1))
            self.core.pred_head[0] = nn.Linear(320, 256)
            self.rt_head = prediction_head(320, 1)
            del self.core.pred_head
        else:
            # The archived width model expands the four-descriptor variant to six inputs.
            self.descriptor = nn.Sequential(nn.Linear(4, 64), nn.ReLU(), nn.Dropout(0.1))
            self.core.pred_head[0] = nn.Linear(320, 256)
            self.descriptor[0] = nn.Linear(6, 64)

    def forward(self, atoms, angles):
        graph = self.core.encode(atoms, angles)
        if self.endpoint == 'rt':
            value = self.rt_head(torch.cat((graph, self.desc(atoms.descriptor)), dim=1)).flatten()
            return value if self.training else value.clamp(0, 1e8)
        values = self.core.pred_head(torch.cat((graph, self.descriptor(atoms.descriptor)), dim=1))
        return F.softplus(values) * self.core.median_min

    def point(self, atoms, angles):
        values = self(atoms, angles)
        return values if self.endpoint == 'rt' else values[:, 1]


def width_loss(predictions, truth, scale):
    lower, center, upper = predictions.unbind(dim=1)
    residual = (center - truth) / scale
    low_error = (truth - lower) / scale
    high_error = (truth - upper) / scale
    quantiles = (torch.maximum(0.1 * low_error, -0.9 * low_error).mean()
                 + torch.maximum(0.9 * high_error, -0.1 * high_error).mean())
    crossing = (F.relu((lower - center) / scale).mean()
                + F.relu((center - upper) / scale).mean())
    return residual.square().mean() + 0.25 * quantiles + crossing
