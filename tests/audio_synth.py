"""Synthetic dance music for tracker tests: continuous pad and bass, a pitched kick,
high-passed off-beat hats, a snare roll that speeds up through builds, optional room noise."""

import numpy as np
SR=44100
def synth2(bpm, layout, seed=0, noise=0.0):
    """More realistic: continuous pad and bass, high-passed hats, snare roll in builds, kick only in groove/drop."""
    rng=np.random.default_rng(seed); beat_s=60/bpm; nb=int(SR*beat_s)
    t=np.arange(nb)/SR
    kick=np.sin(2*np.pi*(50+80*np.exp(-t*30))*t)*np.exp(-t*10)
    n=rng.standard_normal(nb); hp=np.diff(n,prepend=0); hp=np.diff(hp,prepend=0)/4
    hat=hp*np.exp(-np.maximum(0,t-beat_s/2)*60)*(t>beat_s/2)*0.25
    snare=np.diff(rng.standard_normal(nb),prepend=0)*np.exp(-t*25)*0.3 + np.sin(2*np.pi*190*t)*np.exp(-t*30)*0.2
    out=[];labels=[];k=0
    for name,bars in layout:
        for b in range(bars*4):
            tt=(k*nb+np.arange(nb))/SR
            x=0.06*np.sin(2*np.pi*220*tt)+0.05*np.sin(2*np.pi*330*tt)
            if name in ("groove","drop"): x=x+kick*0.9+hat+0.08*np.sin(2*np.pi*55*tt)
            if name=="build":
                prog=b/(bars*4); x=x+hat*(1+2*prog)
                sub=1 if prog<.5 else (2 if prog<.75 else 4)
                for j in range(sub):
                    st=int(j*nb/sub); seg=snare[:nb-st]*(0.5+prog)
                    x[st:]+=seg
            out.append(x.astype(np.float32)); labels.append(name); k+=1
    a=np.concatenate(out)
    if noise: a=a+np.random.default_rng(1).standard_normal(len(a)).astype(np.float32)*noise
    return a,labels
