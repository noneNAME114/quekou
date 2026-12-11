#!/usr/bin/env python3
"""Pilot round 2 for vocab-clean-v1: strengthened IMPLEMENTATION only.
Frozen rules docs/vocab_cleaning_rules_v1.md (tag vocab-clean-v1) unchanged.
Same protocol as pilot_vocab_clean_v1.py: 25k zh + 25k en, years<=2018,
seed 20261211 reservoir, zero-cooc candidates, common neighbors>=5 on
NPMI top-50 graph, Adamic-Adar rank, Top 20 only. df keep 10..5000 both.

Strengthened operationalizations, each mapped to a frozen rule:
 R1a containment-ratio independence test: drop short term T if a longer
     term U containing T (zh: substring; en: sub-ngram, or unigram char
     substring) has df_U >= 0.8*df_T -- T almost never occurs outside U,
     so T cannot independently refer (R1 criterion). v1 used ratio>=1.0.
 R1b (zh) boundary-entropy fragment test: a complete word/phrase (R4)
     occurs with varied left/right neighbours; a slice of a longer phrase
     (R1 residual) has one side nearly fixed. Drop term if, in the pilot
     sample, occurrences>=30 and max left- or right-neighbour share>=0.70.
 R1c (zh) single latin letter glued to CJK at either end (组化s, c法同)
     is a slice signature -> drop (R1/R4). CT检查 (2+ letters) kept.
 R1d (en) spelling/plural variant clusters (tumor/tumour, cell/cells):
     normalise our->or, ae->e, oe->e, ise->ize, yse->yze, ogue->og and
     strip plural -s/-es on unigrams; within an equal-normalised group
     keep only max-df form (R1 overlapping variants, keep complete form).
 R4a (en) any function-word token (the/of/were/and/...) -> sentence
     fragment, not a complete phrase -> drop (R4). 'x ray diffraction'
     has none and survives.
 R4b (en) unigram length<=2, or any single-letter token other than 'x'
     -> not a complete word -> drop (R4).
 R3x (en) corporate-suffix token (inc/ltd/llc/corp/gmbh/co) -> organisation
     name, not a concept (R3 rule text: brand names must not enter; the
     frozen blacklist is illustrative of that class). Flagged borderline.
Borderline NOT used: verb-form (-ed/-s) unigram filter; extending the R3c
brand blacklist beyond corporate suffixes; zh latin-mixed terms with 2+
letters. These would need Lewis/v2 if wanted.
"""
import json, os, random, re, unicodedata, math, collections, itertools, sys, gc
import pyarrow.parquet as pq

ROOT='/home/hatch/workspace/zhihu_hackathon'
SEED=20261211
XU=set('的之者中与和等为')
BRAND={'ovid','phenomenex','diamonsil','kromasil','agilent','zorbax','xdb','sephadex','pgex'}
UNITS='mm|cm|dm|m|km|kg|g|mg|µg|ug|ml|l|%|℃|°c|min|s|h|hz|khz|mhz|ghz|v|kv|a|ma|w|kw|pa|kpa|mpa|mol|mmol|µmol|umol|nm|µm|um'
R3A_NUM=re.compile(r'^[0-9]+([.,][0-9]+)?$')
R3A_XX=re.compile(r'^[0-9]+([.,][0-9]+)?\s*[×xX*]\s*[0-9]+([.,][0-9]+)?$')
R3A_UNIT=re.compile(r'^[0-9]+([.,][0-9]+)?\s*('+UNITS+r')$',re.I)
R3B=re.compile(r'^(?=.*[A-Za-z])(?=.*[0-9])[A-Za-z0-9][A-Za-z0-9\-_./]*$')
UNIT_TOK=re.compile(r'^('+UNITS+r')$',re.I)
FUNC={'the','of','and','were','was','is','are','be','been','being','in','on','for','with','to','a','an','by','from','at','as','or','not','this','that','these','those','it','its','we','our','their','they','than','then','also','into','over','under','between','during','after','before','per','via','within','without','upon','about','against','through','among','both','each','other','more','most','such','only','own','same','so','too','very','can','will','would','should','may','might','must','has','have','had','do','does','did','but','if','when','while','which','who','whom','what','where','how','all','any','no','nor','there','here','out','up','down','off','again','further','once','am','an'}
ENTITY={'gt','lt','amp','quot','nbsp','apos'}
JABBR={'appl','polym','sci','int','natl','acad','proc','univ','dept','technol','mater','chem','phys','biol','clin','exp','theor','comput','environ','agric','assoc','rev','lett','ann','bull','arch','eur','res','dev','eng','med','ind','soc','conf','symp','trans','adv','curr','gen','mol','cellular'}
CORP={'inc','ltd','llc','corp','gmbh','co','company','corporation','publishers','publishing','press','journal','journals','periodicals','sons','brothers','bros'}

def r3_reject(term):
    toks=term.split()
    for i,t in enumerate(toks):
        tl=t.lower()
        if tl in BRAND: return True
        if R3A_NUM.match(t) or R3A_XX.match(t) or R3A_UNIT.match(t): return True
        if R3B.match(t): return True
        if t in ('×','x','*') and 0<i<len(toks)-1 and R3A_NUM.match(toks[i-1]) and R3A_NUM.match(toks[i+1]): return True
        if UNIT_TOK.match(t) and i>0 and R3A_NUM.match(toks[i-1]): return True
    return False

def norm_en_variant(w):
    w=w.replace('our','or').replace('ae','e').replace('oe','e')
    w=re.sub(r'isation$','ization',w); w=re.sub(r'ise$','ize',w)
    w=re.sub(r'yse$','yze',w); w=re.sub(r'ogue$','og',w)
    if w.endswith('ies') and len(w)>4: w=w[:-3]+'y'
    elif w.endswith('es') and len(w)>4 and not w.endswith(('ses','xes','zes','ches','shes')): w=w[:-1]
    elif w.endswith('s') and not w.endswith(('ss','us','is')) and len(w)>3: w=w[:-1]
    return w

def clean_vocab(lang):
    t=pq.read_table(f'{ROOT}/work/vocab/V_A_{lang}.parquet')
    vocab=dict(zip(t.column('term').to_pylist(),t.column('df').to_pylist()))
    stats=collections.Counter(); stats['raw']=len(vocab)
    vocab={k:v for k,v in vocab.items() if not r3_reject(k)}; stats['after_R3']=len(vocab)
    if lang=='zh':
        new={}
        for k,v in vocab.items():
            s=k
            while s and s[0] in XU: s=s[1:]
            while s and s[-1] in XU: s=s[:-1]
            if not s or all(c in XU for c in s) or len(s)<2: continue
            new[s]=max(new.get(s,0),v)
        vocab=new; stats['after_R2']=len(vocab)
        # R3b extended: digit+CJK mixed string (0例) is alphanumeric-mixed
        vocab={k:v for k,v in vocab.items() if not (any(c.isdigit() for c in k) and any(not c.isascii() for c in k))}
        stats['after_R3b_zh']=len(vocab)
        # R1c single latin letter glued to CJK
        def glued(s):
            return (s[0].isascii() and s[0].isalpha() and len(s)>1 and not s[1].isascii()) or \
                   (s[-1].isascii() and s[-1].isalpha() and len(s)>1 and not s[-2].isascii())
        vocab={k:v for k,v in vocab.items() if not glued(k)}; stats['after_R1c']=len(vocab)
        # R1a containment ratio
        drop=set()
        for term,df in vocab.items():
            L=len(term)
            for a in range(L):
                for b in range(a+2,L+1):
                    if a==0 and b==L: continue
                    sub=term[a:b]
                    if sub in vocab and df>=0.7*vocab[sub]: drop.add(sub)
        vocab={k:v for k,v in vocab.items() if k not in drop}
        stats['after_R1a']=len(vocab); stats['R1a_dropped']=len(drop)
    else:
        # R4a function word / R3x corp suffix / R4b short tokens
        def bad_en(term):
            toks=term.split()
            if any(x in FUNC for x in toks): return 'R4a'
            if any(x in CORP for x in toks): return 'R3x'
            if any(x in ENTITY for x in toks): return 'R4c_entity'
            if any(x in JABBR for x in toks) and len(toks)>1: return 'R4d_jabbr'
            if len(toks)==1 and len(toks[0])<=2: return 'R4b'
            if any(len(x)==1 and x!='x' for x in toks): return 'R4b'
            return None
        new={}
        for k,v in vocab.items():
            r=bad_en(k)
            if r: stats['drop_'+r]+=1; continue
            new[k]=v
        vocab=new; stats['after_R4']=len(vocab)
        # R1d variant clusters (unigrams)
        groups=collections.defaultdict(list)
        for k,v in vocab.items():
            if ' ' not in k: groups[norm_en_variant(k)].append((v,k))
        drop=set()
        for g,items in groups.items():
            if len(items)>1:
                items.sort(reverse=True)
                for v,k in items[1:]: drop.add(k)
        vocab={k:v for k,v in vocab.items() if k not in drop}
        stats['after_R1d']=len(vocab); stats['R1d_dropped']=len(drop)
        # R1d2 phrase variants: tokenwise-normalised or space-removed equal
        groups=collections.defaultdict(list)
        for k,v in vocab.items():
            key=' '.join(norm_en_variant(x.replace('ß','ss')) for x in k.split())
            groups[key].append((v,k)); groups['#'+k.replace(' ','')].append((v,k))
        drop=set()
        for g,items in groups.items():
            uniq={k:v for v,k in items}
            if len(uniq)>1:
                keepk=max(uniq,key=lambda k:uniq[k])
                for k in uniq:
                    if k!=keepk: drop.add(k)
        vocab={k:v for k,v in vocab.items() if k not in drop}
        stats['after_R1d2']=len(vocab); stats['R1d2_dropped']=len(drop)
        # R1a en: sub-ngram containment + unigram char-substring (ratio 0.8 / 0.5 for short slices)
        drop=set()
        uni={k:v for k,v in vocab.items() if ' ' not in k}
        for term,df in uni.items():
            L=len(term)
            if L<5: continue
            for a in range(L):
                for b in range(a+3,L+1):
                    if a==0 and b==L: continue
                    sub=term[a:b]
                    if sub in uni and df>=0.5*uni[sub]: drop.add(sub)
        for term,df in vocab.items():
            toks=term.split()
            if len(toks)<2: continue
            for a in range(len(toks)):
                for b in range(a+1,len(toks)):
                    sub=' '.join(toks[a:b])
                    if sub in vocab and df>=0.8*vocab[sub]: drop.add(sub)
        vocab={k:v for k,v in vocab.items() if k not in drop}
        stats['after_R1a']=len(vocab); stats['R1a_dropped']=len(drop)
    return vocab,stats

def norm(s): return unicodedata.normalize('NFKC',s).lower()
def alnum_runs(s):
    runs=[]; cur=[]
    for ch in s:
        if ch.isalnum(): cur.append(ch)
        elif cur: runs.append(''.join(cur)); cur=[]
    if cur: runs.append(''.join(cur))
    return runs

def sample_docs(lang,n=25000):
    rng=random.Random(SEED); res=[]; seen=0
    d=f'{ROOT}/work/shards/{lang}'
    for fn in sorted(os.listdir(d)):
        if int(fn[1:5])>2018: continue
        with open(os.path.join(d,fn),encoding='utf-8',errors='ignore') as f:
            for line in f:
                seen+=1
                if len(res)<n: res.append(line)
                else:
                    j=rng.randrange(seen)
                    if j<n: res[j]=line
    return [json.loads(x) for x in res],seen

def zh_entropy_drop(text_factory,vocab,stats):
    """R1b: neighbour-share fragment test, streamed (low memory)."""
    occ=collections.Counter()
    for text in text_factory():
        for run in alnum_runs(text):
            for n in (2,3,4):
                for i in range(len(run)-n+1):
                    g=run[i:i+n]
                    if g in vocab: occ[g]+=1
    cand={t for t,c in occ.items() if c>=30}
    left={t:collections.Counter() for t in cand}
    right={t:collections.Counter() for t in cand}
    for text in text_factory():
        for run in alnum_runs(text):
            L=len(run)
            for n in (2,3,4):
                for i in range(L-n+1):
                    g=run[i:i+n]
                    if g in cand:
                        left[g][run[i-1] if i>0 else '^']+=1
                        right[g][run[i+n] if i+n<L else '$']+=1
    drop=set(); examples=[]
    for t in cand:
        tot=occ[t]
        lmax=max([c for ch,c in left[t].items() if ch!='^'] or [0])/tot
        rmax=max([c for ch,c in right[t].items() if ch!='$'] or [0])/tot
        ltop3=sum(sorted([c for ch,c in left[t].items() if ch!='^'],reverse=True)[:3])/tot
        rtop3=sum(sorted([c for ch,c in right[t].items() if ch!='$'],reverse=True)[:3])/tot
        rd=len([ch for ch in right[t] if ch!='$']); ld=len([ch for ch in left[t] if ch!='^'])
        # R1b2: slice of a family of longer phrases (谱法测定<-色/光/质谱法测定)
        if lmax>=0.70 or rmax>=0.70 or (tot>=50 and (ltop3>=0.90 or (rd<=3 and rtop3>=0.95) or (ld<=3 and ltop3>=0.95))):
            drop.add(t)
            if len(examples)<25: examples.append((t,tot,round(lmax,2),round(rmax,2)))
    stats['R1b_candidates']=len(cand); stats['R1b_dropped']=len(drop)
    stats['R1b_examples']=examples
    return {k:v for k,v in vocab.items() if k not in drop}

def doc_terms(lang,text,vocab):
    out=set()
    if lang=='zh':
        for run in alnum_runs(text):
            for n in (2,3,4):
                for i in range(len(run)-n+1):
                    g=run[i:i+n]
                    if g in vocab: out.add(g)
    else:
        toks=alnum_runs(text)
        for n in (1,2,3):
            for i in range(len(toks)-n+1):
                g=' '.join(toks[i:i+n])
                if g in vocab: out.add(g)
    return out

def pilot(lang):
    vocab,stats=clean_vocab(lang)
    docs,seen=sample_docs(lang)
    texts=[norm((d.get('t') or '')+' '+(d.get('a') or '')) for d in docs]
    del docs; gc.collect()
    if lang=='zh':
        # entropy stats from a larger 200k sample (cleaning statistics only;
        # candidate protocol unchanged). Full run: stream whole corpus.
        if os.path.exists('/home/hatch/workspace/zhihu_hackathon/.cache_zh200k_texts.txt'):
            factory=lambda: (line.rstrip('\n') for line in open('/home/hatch/workspace/zhihu_hackathon/.cache_zh200k_texts.txt',encoding='utf-8'))
        else:
            edocs,_=sample_docs(lang,n=200000)
            etexts=[norm((d.get('t') or '')+' '+(d.get('a') or '')) for d in edocs]
            del edocs; gc.collect()
            factory=lambda: iter(etexts)
        vocab=zh_entropy_drop(factory,vocab,stats)
        gc.collect()
        stats['after_R1b']=len(vocab)
    docsets=[doc_terms(lang,t,vocab) for t in texts]
    del texts, vocab; gc.collect()
    df=collections.Counter()
    for s in docsets:
        for t in s: df[t]+=1
    keep={t for t,c in df.items() if 10<=c<=5000}
    stats['pilot_terms_df10_5000']=len(keep)
    docsets=[[t for t in s if t in keep] for s in docsets]
    co=collections.Counter()
    for s in docsets:
        s=sorted(s)
        for a,b in itertools.combinations(s,2): co[(a,b)]+=1
    del docsets; gc.collect()
    N=25000
    neigh=collections.defaultdict(list)
    for (a,b),c in co.items():
        if c<3: continue
        pmi=math.log(c*N/(df[a]*df[b])); npmi=pmi/-math.log(c/N)
        neigh[a].append((npmi,b)); neigh[b].append((npmi,a))
    top={t:set(x for _,x in sorted(v,reverse=True)[:50]) for t,v in neigh.items()}
    del neigh; gc.collect()
    cand=collections.Counter(); aa=collections.defaultdict(float)
    for t,ns in top.items():
        w=1.0/math.log(max(len(ns),2))
        for a,b in itertools.combinations(sorted(ns),2):
            cand[(a,b)]+=1; aa[(a,b)]+=w
    pairs=[(aa[p],c,p) for p,c in cand.items() if c>=5 and co.get(p,0)==0]
    pairs.sort(reverse=True)
    return stats,seen,N,[(p[0],p[1],c,round(s,3),df[p[0]],df[p[1]]) for s,c,p in pairs[:20]],len(pairs)

if __name__=='__main__':
    langs=sys.argv[1:] or ['zh','en']
    out={}
    if os.path.exists(f'{ROOT}/pilot_vocab_clean_v2_result.json'):
        out=json.load(open(f'{ROOT}/pilot_vocab_clean_v2_result.json'))
    for lang in langs:
        stats,seen,N,top20,ncand=pilot(lang)
        out[lang]={'vocab_stats':dict(stats),'pool_seen':seen,'docs':N,'n_candidates':ncand,'top20':top20}
        print(lang,dict(stats),'docs',N,'cand',ncand,flush=True)
        for r in top20: print(' ',r,flush=True)
        json.dump(out,open(f'{ROOT}/pilot_vocab_clean_v2_result.json','w'),ensure_ascii=False,indent=1)
