"""Molecular and method encoders used by the six-descriptor ColGeoGNN."""
import torch
from torch import nn
from torch.nn import functional as F
from torch_geometric.nn import MessagePassing


class AtomEncoder(nn.Module):
    def __init__(self, emb_dim, atom_feature_dims):
        super().__init__()
        self.atom_embedding_list = nn.ModuleList()
        for dim in atom_feature_dims:
            emb = nn.Embedding(dim + 5, emb_dim)
            nn.init.xavier_uniform_(emb.weight.data)
            self.atom_embedding_list.append(emb)

    def forward(self, x):
        x_embedding = 0
        for i in range(x.shape[1]):
            x_embedding = x_embedding + self.atom_embedding_list[i](x[:, i])
        return x_embedding


class BondEncoder(nn.Module):
    def __init__(self, emb_dim, bond_feature_dims):
        super().__init__()
        self.bond_embedding_list = nn.ModuleList()
        for dim in bond_feature_dims:
            emb = nn.Embedding(dim + 5, emb_dim)
            nn.init.xavier_uniform_(emb.weight.data)
            self.bond_embedding_list.append(emb)

    def forward(self, edge_attr):
        bond_embedding = 0
        for i in range(edge_attr.shape[1]):
            bond_embedding = bond_embedding + self.bond_embedding_list[i](edge_attr[:, i])
        return bond_embedding


class RBF(nn.Module):
    def __init__(self, centers, gamma):
        super().__init__()
        self.register_buffer("centers", centers.reshape(1, -1).float())
        self.register_buffer("gamma", gamma.reshape(1).float())

    def forward(self, x):
        x = x.reshape(-1, 1).float()
        return torch.exp(-self.gamma * torch.square(x - self.centers))


class BondFloatRBF(nn.Module):
    def __init__(self, bond_float_names, embed_dim):
        super().__init__()
        self.bond_float_names = list(bond_float_names)
        rbf_params = {
            "bond_length": (torch.arange(0, 2, 0.1), torch.tensor([10.0])),
        }
        self.rbf_list = nn.ModuleList()
        self.linear_list = nn.ModuleList()
        for name in self.bond_float_names:
            if name not in rbf_params:
                raise ValueError(
                    f"Unknown bond feature {name}"
                )
            centers, gamma = rbf_params[name]
            self.rbf_list.append(RBF(centers, gamma))
            self.linear_list.append(nn.Linear(len(centers), embed_dim))

    def forward(self, bond_float_features):
        out_embed = 0
        for i, _ in enumerate(self.bond_float_names):
            rbf_x = self.rbf_list[i](bond_float_features[:, i])
            out_embed = out_embed + self.linear_list[i](rbf_x)
        return out_embed


class BondAngleFloatRBF(nn.Module):
    def __init__(self, bond_angle_float_names, embed_dim):
        super().__init__()
        self.bond_angle_float_names = list(bond_angle_float_names)
        self.angle_rbf = RBF(torch.arange(0, torch.pi, 0.1), torch.tensor([10.0]))
        self.angle_linear = nn.Linear(len(torch.arange(0, torch.pi, 0.1)), embed_dim)
        self.extra_dim = max(len(self.bond_angle_float_names) - 1, 0)
        self.extra_linear = nn.Linear(self.extra_dim, embed_dim) if self.extra_dim > 0 else None

    def forward(self, bond_angle_float_features):
        angle_embed = self.angle_linear(self.angle_rbf(bond_angle_float_features[:, 0]))
        if self.extra_linear is None:
            return angle_embed
        extra_embed = self.extra_linear(bond_angle_float_features[:, 1:].float())
        return angle_embed + extra_embed


class GradientEncoder(nn.Module):
    """Encode the fixed-length water/MeCN(V/V) gradient curve."""

    def __init__(self, gradient_dim: int, hidden_dim: int, emb_dim: int):
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(gradient_dim, hidden_dim),
            nn.LayerNorm(hidden_dim),
            nn.ReLU(),
            nn.Dropout(0.05),
            nn.Linear(hidden_dim, emb_dim),
            nn.ReLU(),
        )

    def forward(self, gradient):
        gradient = gradient.float()
        if gradient.dim() == 1:
            gradient = gradient.view(1, -1)
        return self.net(gradient)


class GINConv(MessagePassing):
    def __init__(self, emb_dim):
        super().__init__(aggr="add")
        self.mlp = nn.Sequential(
            nn.Linear(emb_dim, emb_dim),
            nn.BatchNorm1d(emb_dim),
            nn.ReLU(),
            nn.Linear(emb_dim, emb_dim),
        )
        self.eps = nn.Parameter(torch.zeros(1))

    def forward(self, x, edge_index, edge_attr):
        return self.mlp((1 + self.eps) * x + self.propagate(edge_index, x=x, edge_attr=edge_attr))

    def message(self, x_j, edge_attr):
        return F.relu(x_j + edge_attr)

    def update(self, aggr_out):
        return aggr_out


class GINNodeEmbedding(nn.Module):
    def __init__(
        self,
        num_layers,
        emb_dim,
        atom_feature_dims,
        bond_feature_dims,
        bond_float_names,
        bond_angle_float_names,
        drop_ratio=0.5,
        JK="last",
        residual=False,
    ):
        super().__init__()
        if num_layers < 2:
            raise ValueError("Number of GNN layers must be greater than 1.")

        self.num_layers = num_layers
        self.drop_ratio = drop_ratio
        self.JK = JK
        self.residual = residual
        self.num_bond_cate_features = len(bond_feature_dims)

        self.atom_encoder = AtomEncoder(emb_dim, atom_feature_dims)
        self.bond_encoder = BondEncoder(emb_dim, bond_feature_dims)
        self.bond_float_encoder = BondFloatRBF(bond_float_names, emb_dim)

        self.convs = nn.ModuleList()
        self.convs_bond_angle = nn.ModuleList()
        self.convs_bond_embedding = nn.ModuleList()
        self.convs_bond_float = nn.ModuleList()
        self.convs_angle_float = nn.ModuleList()

        for _ in range(num_layers):
            self.convs.append(GINConv(emb_dim))
            self.convs_bond_angle.append(GINConv(emb_dim))
            self.convs_bond_embedding.append(BondEncoder(emb_dim, bond_feature_dims))
            self.convs_bond_float.append(BondFloatRBF(bond_float_names, emb_dim))
            self.convs_angle_float.append(BondAngleFloatRBF(bond_angle_float_names, emb_dim))

    def split_edge_features(self, edge_attr):
        cate = edge_attr[:, : self.num_bond_cate_features].long()
        floats = edge_attr[:, self.num_bond_cate_features :].float()
        return cate, floats
