"""Rebuilds app/langid.json. Run from an empty folder: python train_langid.py
Data (downloaded, not stored in this repo): Google FLEURS transcripts (CC BY 4.0) and Amazon MASSIVE (CC BY 4.0).
Needs: pip install scikit-learn numpy"""
import os; os.makedirs("data", exist_ok=True)
import urllib.request,gzip,json,os,concurrent.futures as cf
F=dict(en='en_us',hi='hi_in',mr='mr_in',gu='gu_in',ta='ta_in',te='te_in',bn='bn_in',kn='kn_in',ml='ml_in',pa='pa_in',ur='ur_pk',zh='cmn_hans_cn',es='es_419',fr='fr_fr',de='de_de',pt='pt_br',ru='ru_ru',ja='ja_jp',ko='ko_kr',ar='ar_eg',it='it_it',tr='tr_tr',id='id_id',th='th_th',nl='nl_nl',pl='pl_pl')
def g(u):
    try: return urllib.request.urlopen(u,timeout=60).read()
    except Exception as e: return None
def one(l):
    out={'fleurs_train':[],'fleurs_test':[],'mas_train':[],'mas_test':[]}
    for sp,k in(('train','fleurs_train'),('test','fleurs_test')):
        b=g(f'https://huggingface.co/datasets/google/fleurs/resolve/main/data/{F[l]}/{sp}.tsv')
        if b: out[k]=sorted({r.split('\t')[2] for r in b.decode().split('\n') if r.count('\t')>3})
        m='zh-CN' if l=='zh' else l
        b=g(f'https://huggingface.co/datasets/mteb/amazon_massive_intent/resolve/main/{sp}/{m}.json.gz')
        if b: out['mas_'+sp]=sorted({json.loads(x)['text'] for x in gzip.decompress(b).decode().splitlines() if x.strip()})
    json.dump(out,open(f'data/{l}.json','w'),ensure_ascii=False); return l,{k:len(v) for k,v in out.items()}
with cf.ThreadPoolExecutor(6) as ex:
    for r in ex.map(one,F): print(*r)

import json,random,re,unicodedata,collections
import numpy as np
from sklearn.feature_extraction.text import CountVectorizer
from sklearn.linear_model import LogisticRegression
random.seed(1)
G={'devanagari':['hi','mr'],'arabic':['ar','ur'],'latin':['en','es','fr','de','pt','it','tr','id','nl','pl']}
D={l:json.load(open(f'data/{l}.json')) for g in G.values() for l in g}
def norm(t):
    t=unicodedata.normalize('NFC',t).lower()
    return ' '.join(re.sub(r"[^\w\s'\u0900-\u097f]|[\d_]",' ',t).split())
SC={'devanagari':r'[\u0900-\u097f]','arabic':r'[\u0600-\u06ff]','latin':r'[a-z\u00c0-\u024f]'}
def keep(t,g):  # Hinglish etc: judge by the group's own script
    return ' '.join(w for w in norm(t).split() if re.search(SC[g],w)) if g!='latin' else norm(t)
def windows(ts,g,n,lo=2,hi=9):
    o=[]
    while len(o)<n:
        w=keep(random.choice(ts),g).split()
        if len(w)<2: continue
        k=random.randint(lo,hi); i=random.randrange(max(1,len(w)-k+1)); o.append(' '.join(w[i:i+k]))
    return o
model={}
for g,ls in G.items():
    X,Y=[],[]
    for l in ls:
        d=D[l]; a=windows(d['fleurs_train'],g,14000)
        if d['mas_train'] and g!='devanagari': a+=windows(d['mas_train'],g,14000)   # Marathi has no MASSIVE: keep hi/mr equal
        X+=a;Y+=[l]*len(a)
    v=CountVectorizer(analyzer='char_wb',ngram_range=(1,4),min_df=8,max_features=9000 if g=='latin' else 6000,binary=True,lowercase=False)
    A=v.fit_transform(X); c=LogisticRegression(C=1.0,max_iter=400).fit(A,Y)
    for k in ('fleurs_test','mas_test'):
        for lo,hi in((2,3),(4,8)):
            T=[(l,t) for l in ls if D[l][k] for t in windows(D[l][k],g,800,lo,hi)]
            P=c.predict(v.transform([t for _,t in T])); print(g,k,f'{lo}-{hi} words',f'{np.mean([p==l for p,(l,_) in zip(P,T)]):.1%}',{l:f'{np.mean([p==l for p,(q,_) in zip(P,T) if q==l]):.0%}' for l in ls if D[l][k]})
    W=c.coef_ if len(c.classes_)>2 else np.vstack([-c.coef_[0]/2,c.coef_[0]/2]); b=c.intercept_ if len(c.classes_)>2 else [-c.intercept_[0]/2,c.intercept_[0]/2]
    model[g]={'langs':list(c.classes_),'bias':[round(float(x),2) for x in b],'w':{f:[round(float(x),2) for x in W[:,i]] for f,i in v.vocabulary_.items() if np.abs(W[:,i]).max()>.05}}
json.dump(model,open('langid.json','w'),ensure_ascii=False,separators=(',',':'))
