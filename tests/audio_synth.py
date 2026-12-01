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


def synth3(bpm, layout, seed=0, noise=0.0, variant=0):
    """Every section as dance tracks build them, for section-detection accuracy:
    intro: kick and a thin pad. groove: kick, bass, off-beat hats. build: no kick, a
    noise riser and a snare roll speeding up. drop: kick, bass, hats, claps and a loud
    lead. break: pads only. outro: kick and hats thinning out as the level falls.
    ``variant=1`` makes it harder, as many real tracks are: builds keep a kick that rolls
    from quarters to sixteenths, breaks hold a sustained sub bass, and drops are only a
    little louder than the groove."""
    rng = np.random.default_rng(seed)
    beat_s = 60 / bpm
    nb = int(SR * beat_s)
    t = np.arange(nb) / SR
    kick = np.sin(2 * np.pi * (50 + 80 * np.exp(-t * 30)) * t) * np.exp(-t * 10)
    n = rng.standard_normal(nb)
    hp = np.diff(np.diff(n, prepend=0), prepend=0) / 4
    hat = hp * np.exp(-np.maximum(0, t - beat_s / 2) * 60) * (t > beat_s / 2) * 0.25
    snare = np.diff(rng.standard_normal(nb), prepend=0) * np.exp(-t * 25) * 0.3 + np.sin(2 * np.pi * 190 * t) * np.exp(-t * 30) * 0.2
    clap = np.diff(rng.standard_normal(nb), prepend=0) * np.exp(-t * 18) * 0.25
    out, labels, k = [], [], 0
    for name, bars in layout:
        nbeats = bars * 4
        for b in range(nbeats):
            prog = b / nbeats
            tt = (k * nb + np.arange(nb)) / SR
            pad = 0.06 * np.sin(2 * np.pi * 220 * tt) + 0.05 * np.sin(2 * np.pi * 330 * tt)
            bass = 0.10 * np.sin(2 * np.pi * 55 * tt) * (0.6 + 0.4 * np.exp(-((tt % beat_s) - beat_s / 2) ** 2 * 400))
            lead = 0.08 * np.sign(np.sin(2 * np.pi * 440 * tt)) * (0.5 + 0.5 * np.sin(2 * np.pi * tt / beat_s / 2))
            if name == "intro":
                x = 0.5 * pad + kick * 0.7 + (hat * 0.5 if prog > 0.5 else 0)
            elif name == "groove":
                x = pad + kick * 0.85 + hat + bass
            elif name == "build" and variant:
                riser = np.diff(rng.standard_normal(nb), prepend=0).astype(np.float64) * (0.03 + 0.2 * prog)
                x = pad + hat * (1 + prog) + riser
                sub = 1 if prog < .5 else (2 if prog < .75 else 4)
                for j in range(sub):
                    st = int(j * nb / sub)
                    x[st:] += kick[:nb - st] * 0.7
            elif name == "build":
                riser = np.diff(rng.standard_normal(nb), prepend=0).astype(np.float64) * (0.03 + 0.25 * prog)
                x = pad + hat * (1 + 2 * prog) + riser
                sub = 1 if prog < .5 else (2 if prog < .75 else 4)
                for j in range(sub):
                    st = int(j * nb / sub)
                    x[st:] += snare[:nb - st] * (0.5 + prog)
            elif name == "drop" and variant:
                x = pad + kick * 0.9 + hat * 1.1 + bass * 1.1 + 0.5 * lead
            elif name == "break" and variant:
                x = pad * 1.4 + 0.08 * np.sin(2 * np.pi * 55 * tt) + 0.3 * lead * (0.5 + 0.5 * prog)
            elif name == "drop":
                x = pad + kick * 1.0 + hat * 1.2 + bass * 1.3 + lead + (clap if (k % 2) else 0)
            elif name == "break":
                x = pad * 1.6 + 0.4 * lead * (0.5 + 0.5 * prog)
            else:   # outro
                fade = 1.0 - 0.7 * prog
                x = (0.5 * pad + kick * 0.75 + (hat * 0.6 if prog < 0.5 else 0)) * fade
            out.append(np.asarray(x, dtype=np.float32))
            labels.append(name)
            k += 1
    a = np.concatenate(out)
    if noise:
        a = a + np.random.default_rng(seed + 1).standard_normal(len(a)).astype(np.float32) * noise
    return a, labels
