"""RDKit renderer for two-dimensional molecule previews."""

from functools import lru_cache
from io import BytesIO


@lru_cache(maxsize=512)
def molecule_png(smiles, width=280, height=190):
    """Return PNG bytes for a SMILES string, or None when it cannot be parsed."""
    if not smiles:
        return None
    try:
        from rdkit import Chem
        from rdkit.Chem import Draw
        molecule = Chem.MolFromSmiles(smiles)
        if molecule is None:
            return None
        image = Draw.MolToImage(molecule, size=(width, height), kekulize=True)
    except Exception:
        return None
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
