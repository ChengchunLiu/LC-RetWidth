"""Predict with the frozen ensemble or compare its output with archived predictions."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import torch

from colgeognn import ColGeoGNN, SEEDS
from data import HERE, Library, loader


@torch.inference_mode()
def predictions(model, batches, device):
    model.eval()
    return np.concatenate([model.point(a.to(device), b.to(device)).cpu().numpy()
                           for a, b in batches]).astype(np.float64)


def scores(measured, predicted):
    observed = np.asarray(measured, dtype=np.float64)
    residual = np.asarray(predicted, dtype=np.float64) - observed
    return {
        'r2': float(1 - np.sum(residual**2) / np.sum((observed - observed.mean())**2)),
        'mae_s': float(60 * abs(residual).mean()),
        'mape_pct': float(100 * (abs(residual) / observed).mean()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--split', choices=['validation', 'test'], help='Replay a frozen evaluation cohort.')
    mode.add_argument('--compound', help='Catalogue identifier from the model-input register.')
    mode.add_argument('--smiles', help='SMILES for a structure, including a new molecule; requires RDKit.')
    parser.add_argument('--method', help='A measured method identifier, e.g. C03-2. Omit for all 40.')
    parser.add_argument('--endpoint', choices=['rt','fwhm','both'], default='both')
    parser.add_argument('--seeds', nargs='+', type=int, choices=SEEDS, default=list(SEEDS))
    parser.add_argument('--device', default='cpu')
    parser.add_argument('--threads', type=int, default=2)
    parser.add_argument('--checkpoint', type=Path, help='Evaluate a single retrained state dict; set --endpoint.')
    parser.add_argument('--data-dir', type=Path, default=HERE.parent/'data')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--verify', action='store_true', help='Check each member against archived split predictions.')
    args=parser.parse_args()
    if args.checkpoint and (args.endpoint=='both' or args.verify):
        parser.error('Set one --endpoint for a retrained checkpoint; --verify compares the distributed members only')
    if args.verify and not args.split:
        parser.error('--verify requires --split')
    if args.split and args.method:
        parser.error('For frozen cohort replay omit --method')
    if len(set(args.seeds)) != len(args.seeds) or args.threads < 1:
        parser.error('Seeds must be unique and threads positive')
    torch.set_num_threads(args.threads)
    device=torch.device(args.device)
    library=Library(args.data_dir)
    if args.split:
        table=library.measurements(args.split)
    else:
        if args.compound and args.compound not in library.structures:
            parser.error('Unknown catalogue identifier')
        struct=library.structures[args.compound] if args.compound else library.prepare_smiles(args.smiles)
        methods=[args.method] if args.method else library.methods.method.tolist()
        table=pd.DataFrame({'canonical_model_structure':struct,'method':methods})
        if args.compound:
            table['compound']=args.compound
        table=table.merge(library.methods.iloc[:,:5], on='method', how='left',validate='one_to_one')
    result=table[[c for c in ['row_id','sample_id','compound','canonical_model_structure','method',
                              'column','temperature_C','flow_mL_min','gradient'] if c in table]].copy()
    checks=json.loads((HERE/'checkpoint_sha256.json').read_text())
    targets=['rt','fwhm'] if args.endpoint=='both' else [args.endpoint]
    if args.verify:
        archive=pd.read_csv(args.data_dir/'04_unseen_compounds/full_pool_predictions.csv.gz',
                            float_precision='round_trip')
    for target in targets:
        batches=loader(library,table)
        model=ColGeoGNN(target,library.state['width_train_median_min']).to(device)
        members=[]
        if args.verify:
            reference=archive.loc[(archive.model=='ColGeoGNN') & (archive.target==target)
                                  & (archive.split==args.split)].set_index('row_id').loc[table.row_id]
        files=[args.checkpoint] if args.checkpoint else [HERE/'weights'/f'{target}_{s}.pt' for s in args.seeds]
        for index,file in enumerate(files):
            if not args.checkpoint and hashlib.sha256(file.read_bytes()).hexdigest()!=checks[file.name]:
                raise ValueError(f'Checkpoint checksum mismatch: {file.name}')
            model.load_state_dict(torch.load(file,map_location=device,weights_only=True),strict=True)
            pred=predictions(model,batches,device)
            if args.verify:
                np.testing.assert_allclose(pred,reference[f'seed_{args.seeds[index]}_min'],rtol=1e-5,atol=2e-5)
            members.append(pred)
        ensemble=np.mean(members,axis=0)
        result[f'predicted_{target}_min']=ensemble
        if target=='fwhm':
            result['predicted_fwhm_s']=60*ensemble
        if args.split:
            print(json.dumps({'split':args.split,'endpoint':target,'records':len(result),
                              'members':len(members),**scores(table[target+'_min'],ensemble)}))
    if args.output:
        result.to_csv(args.output,index=False)
    elif not args.split:
        print(result.to_csv(index=False),end='')


if __name__=='__main__':
    main()
