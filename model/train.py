"""Retrain one six-descriptor ColGeoGNN member on the manuscript's fixed compound split."""
import argparse
import hashlib
import json
import os
import random
from pathlib import Path

os.environ.setdefault('CUBLAS_WORKSPACE_CONFIG', ':4096:8')
import numpy as np
import pandas as pd
import torch
from torch.nn import functional as F

from colgeognn import ColGeoGNN, SEEDS, width_loss
from data import HERE, Library, loader
from predict import predictions, scores


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--endpoint',choices=['rt','fwhm'],required=True)
    parser.add_argument('--seed',type=int,required=True)
    parser.add_argument('--data-dir',type=Path,default=HERE.parent/'data')
    parser.add_argument('--output',type=Path,required=True,help='New directory for this fit.')
    parser.add_argument('--device',default='cpu',help='cpu or cuda:0')
    parser.add_argument('--epochs',type=int,default=200)
    parser.add_argument('--threads',type=int,default=2)
    args=parser.parse_args()
    if args.epochs<1 or args.threads<1:
        parser.error('Epochs and threads must be positive')
    if args.output.exists():
        parser.error('Choose a new output directory so a previous fit is not overwritten')
    library=Library(args.data_dir)
    train=library.measurements('train')
    validation=library.measurements('validation')
    y_val=validation[args.endpoint+'_min'].to_numpy()
    if set(train.parent) & set(validation.parent):
        raise ValueError('Training/validation parent leakage')
    # Only the original parent split is supported because the frozen molecular and
    # column scalers were fitted on exactly its 5,345 training measurements.
    train_hash=hashlib.sha256(np.asarray(train.row_id.to_numpy(),dtype='<i8').tobytes()).hexdigest()
    if train_hash!=library.state['train_rows_sha256']:
        raise ValueError('Training rows differ from the split that defined the frozen scalers')
    y=train[args.endpoint+'_min'].to_numpy()
    scale=max(float(y.std(ddof=0)),1e-6)
    median=float(train.fwhm_min.median())
    if not np.isclose(median,library.state['width_train_median_min'],rtol=0,atol=1e-12):
        raise ValueError('Training width median differs from frozen design')
    torch.set_num_threads(args.threads)
    device=torch.device(args.device)
    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    torch.cuda.manual_seed_all(args.seed)
    torch.backends.cudnn.benchmark=False
    torch.backends.cudnn.deterministic=True
    torch.use_deterministic_algorithms(True)
    train_loader=loader(library,train,args.endpoint,shuffle=True,seed=args.seed)
    val_loader=loader(library,validation,seed=args.seed)
    model=ColGeoGNN(args.endpoint,median).to(device)
    width=args.endpoint=='fwhm'
    optimizer=torch.optim.AdamW(model.parameters(),lr=0.001,weight_decay=1e-4 if width else 1e-5)
    scheduler=torch.optim.lr_scheduler.ReduceLROnPlateau(optimizer,mode='min',factor=0.5,patience=8)
    directory=args.output
    directory.mkdir(parents=True,exist_ok=False)
    history=[]
    best=float('inf')
    last_best=0
    for epoch in range(1,args.epochs+1):
        model.train()
        for atoms,angles in train_loader:
            atoms,angles=atoms.to(device),angles.to(device)
            optimizer.zero_grad(set_to_none=True)
            pred=model(atoms,angles)
            loss=(width_loss(pred,atoms.y,scale) if width
                  else F.smooth_l1_loss(pred,atoms.y,beta=1.0))
            if not torch.isfinite(loss):
                raise ValueError('Nonfinite training loss')
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(),5.0,error_if_nonfinite=True)
            optimizer.step()
        valid=predictions(model,val_loader,device)
        metric=scores(y_val,valid)
        value=(max(min(metric['mae_s']/8,metric['mape_pct']/20),(1-metric['r2'])/0.1)
               if width else metric['mae_s']/60)
        scheduler.step(value)
        if value<best-(0.001 if width else 0.0001):
            best=value
            last_best=epoch
            tmp=directory/'model.pt.tmp'
            torch.save(model.state_dict(),tmp)
            tmp.replace(directory/'model.pt')
        history.append(dict(epoch=epoch,selection_score=value,**metric))
        print(json.dumps(history[-1]),flush=True)
        if epoch-last_best>=25:
            break
    pd.DataFrame(history).to_csv(directory/'validation_history.csv',index=False)
    meta={'endpoint':args.endpoint,'seed':args.seed,'epochs':epoch,'best_epoch':last_best,
          'train_records':len(train),'validation_records':len(validation),
          'train_rows_sha256':train_hash,'train_target_sd_min':scale,
          'width_train_median_min':median,'validation_score':best}
    (directory/'fit.json').write_text(json.dumps(meta,indent=2)+'\n')


if __name__=='__main__':
    main()
