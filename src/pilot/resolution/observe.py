"""Bounded page observation. The in-page script is a fixed constant (never model- or page-supplied). It reads structure and short labels only:
no input values, no script contents, no hidden inputs, no raw HTML. Output size and candidate count are capped."""
from __future__ import annotations

import json
import secrets
import time

from playwright.async_api import Page

from .models import CandidateFingerprint, ElementCandidate, PageObservation

MAX_SCAN, MAX_CANDIDATES, MAX_BYTES, STR = 400, 80, 40_000, 80

_JS = r"""
(args) => {
  const {nonce, prevNonce, maxScan, maxCand, S} = args;
  const norm = s => (s||'').replace(/\s+/g,' ').trim();
  const cut = (s,n=S) => norm(s).slice(0,n);
  const SKIP = new Set(['SCRIPT','STYLE','TEXTAREA','SELECT','OPTION','NOSCRIPT','INPUT','TEMPLATE']);
  const safeText = (el, limit=200) => { let out=''; const w=document.createTreeWalker(el, NodeFilter.SHOW_TEXT|NodeFilter.SHOW_ELEMENT, {acceptNode:n=>{ if(n.nodeType===1) return SKIP.has(n.tagName)?NodeFilter.FILTER_REJECT:NodeFilter.FILTER_SKIP; return NodeFilter.FILTER_ACCEPT; }});
    while(w.nextNode() && out.length<limit) out += ' '+w.currentNode.nodeValue; return norm(out).slice(0,limit); };
  const sel = 'input,select,textarea,button,a[href],summary,[role=button],[role=link],[role=textbox],[role=combobox],[role=checkbox],[role=switch],[role=menuitem],[role=tab],[contenteditable=""],[contenteditable=true]';
  const all = Array.from(document.querySelectorAll(sel)).slice(0, maxScan);
  const forms = Array.from(document.forms);
  const heads = Array.from(document.querySelectorAll('h1,h2,h3,h4,legend,[role=heading],caption')).slice(0,80);
  const modals = Array.from(document.querySelectorAll('dialog[open],[aria-modal=true],[role=dialog]')).filter(m=>m.getClientRects().length);
  const vis = el => { const r = el.getBoundingClientRect(); if(!(r.width>0 && r.height>0)) return false; for(let e=el;e;e=e.parentElement){ const cs=getComputedStyle(e); if(cs.display==='none'||cs.visibility==='hidden'||parseFloat(cs.opacity)===0) return false; if(e.getAttribute && (e.getAttribute('aria-hidden')==='true'||e.hidden)) return false; } return true; };
  const implicitRole = el => { const t=el.tagName.toLowerCase(), ty=(el.getAttribute('type')||'text').toLowerCase();
    if(el.getAttribute('role')) return el.getAttribute('role').split(' ')[0];
    if(t==='button') return 'button'; if(t==='a') return 'link'; if(t==='select') return el.multiple||el.size>1?'listbox':'combobox'; if(t==='textarea') return 'textbox'; if(t==='summary') return 'button';
    if(t==='input'){ if(['button','submit','reset','image'].includes(ty)) return 'button'; if(ty==='checkbox') return 'checkbox'; if(ty==='radio') return 'radio'; return 'textbox'; }
    return 'generic'; };
  const byId = id => id? document.getElementById(id):null;
  const labelOf = el => { let l=''; const lb=el.getAttribute('aria-labelledby'); if(lb) l=lb.split(/\s+/).map(i=>byId(i)?safeText(byId(i),S):'').join(' ');
    if(!l && el.getAttribute('aria-label')) l=el.getAttribute('aria-label');
    if(!l && el.id){ const f=document.querySelector('label[for="'+CSS.escape(el.id)+'"]'); if(f) l=safeText(f,S); }
    if(!l){ const p=el.closest('label'); if(p) l=safeText(p,S); }
    return cut(l); };
  const nameOf = (el,role,label) => { if(label) return label; const t=el.tagName.toLowerCase();
    if(t==='input' && ['button','submit','reset'].includes((el.type||'').toLowerCase())) return cut(el.value||el.getAttribute('value')||'');
    if(t==='input' && el.type==='image') return cut(el.alt);
    const tx=safeText(el,S); if(tx) return tx; return cut(el.getAttribute('title')||el.getAttribute('placeholder')||''); };
  const sectionOf = el => { const parts=[]; const fs=el.closest('fieldset'); if(fs){ const lg=fs.querySelector(':scope > legend'); if(lg) parts.push(cut(safeText(lg,S))); }
    const g=el.closest('[role=group],[role=region],[role=dialog],dialog,form,section,article,nav,header,footer,aside,table');
    if(g){ const al=g.getAttribute('aria-label'); const lb=g.getAttribute('aria-labelledby'); if(al) parts.push(cut(al)); else if(lb) parts.push(cut(safeText(byId(lb)||g,S))); else if(g.tagName==='NAV'||g.tagName==='HEADER'||g.tagName==='FOOTER'||g.tagName==='ASIDE') parts.push(g.tagName.toLowerCase()); }
    let last=null; for(const h of heads){ if(h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) last=h; else break; }
    if(last) parts.push(cut(safeText(last,S))); return parts.filter(Boolean).join(' > ').slice(0,S*2); };
  const path = el => { const p=[]; let e=el; for(let i=0;i<3 && e;i++){ p.push(e.tagName.toLowerCase()); e=e.parentElement; } return p.join('<'); };
  const fnv = s => { let h=0x811c9dc5; for(let i=0;i<s.length;i++){ h^=s.charCodeAt(i); h=Math.imul(h,0x01000193)>>>0; } return h.toString(16).padStart(8,'0'); };
  const out=[]; let truncated = all.length>=maxScan;
  const ordered = all.map((el,i)=>({el,i,v:vis(el)})).filter(x=>!(x.el.tagName==='INPUT' && x.el.type==='hidden'));
  ordered.sort((a,b)=> (b.v-a.v) || (a.i-b.i));
  if(ordered.length>maxCand) truncated=true;
  const pick = ordered.slice(0,maxCand).sort((a,b)=>a.i-b.i);
  pick.forEach((x,k)=>{ const el=x.el; const role=implicitRole(el); const label=labelOf(el); const name=nameOf(el,role,label); const t=el.tagName.toLowerCase();
    const ty=(t==='input'?(el.type||'text'):'').toLowerCase(); const fi=el.form? forms.indexOf(el.form):-1; const sec=sectionOf(el);
    const prev=el.getAttribute('data-pilot-c'); const prevCid=(prev && prev.startsWith(prevNonce+':'))? prev.slice(prevNonce.length+1):null;
    const cid='c'+(k+1); el.setAttribute('data-pilot-c', nonce+':'+cid);
    const r=el.getBoundingClientRect(); const row=el.closest('tr,li,article,[role=row],[role=listitem]'); const attrs={};
    for(const a of ['id','name','data-testid']){ const v=el.getAttribute(a); if(v) attrs[a]=v.slice(0,40); }
    const ph=cut(el.getAttribute('placeholder')||''); const dis=!!el.disabled||el.getAttribute('aria-disabled')==='true';
    const base=[t,role,ty,fi,path(el)].join('|'); const fpf=fnv(base+'|'+name.toLowerCase()+'|'+sec.toLowerCase());
    out.push({cid,tag:t,role,name,text:(['button','link','menuitem','tab'].includes(role)?name:cut(safeText(el,S))),label,input_type:ty,placeholder:ph,attrs,form:fi,section:sec,
      context: row? safeText(row,140):'', neighbors:[], visible:x.v, enabled:!dis, readonly:!!el.readOnly||el.getAttribute('aria-readonly')==='true',
      in_modal: modals.some(m=>m.contains(el)), has_value: ((el.value||'')!==''&&t!=='button'), box:[Math.round(r.x),Math.round(r.y),Math.round(r.width),Math.round(r.height)],
      fp:{full:fpf,struct:fnv(base)}, prev_cid:prevCid}); });
  out.forEach((c,i)=>{ c.neighbors=[out[i-2],out[i-1],out[i+1],out[i+2]].filter(Boolean).map(n=>n.name.slice(0,40)).filter(Boolean); });
  return {path:location.pathname, title:cut(document.title), candidates:out, scanned:all.length, truncated, modal_open:modals.length>0};
}
"""


def new_nonce() -> str:
    return secrets.token_hex(6)


async def observe(page: Page, *, prev_nonce: str = "-", max_candidates: int = MAX_CANDIDATES) -> PageObservation:
    t0 = time.perf_counter(); nonce = new_nonce()
    raw = await page.evaluate(_JS, {"nonce": nonce, "prevNonce": prev_nonce, "maxScan": MAX_SCAN, "maxCand": min(max_candidates, MAX_CANDIDATES), "S": STR})
    cands = [ElementCandidate(**{**c, "box": tuple(c["box"]), "fp": CandidateFingerprint(**c["fp"])}) for c in raw["candidates"]]
    nb = len(json.dumps(raw["candidates"]))
    trunc = bool(raw["truncated"]) or nb > MAX_BYTES
    if nb > MAX_BYTES:                                    # hard byte cap: drop from the tail, mark truncated
        while cands and len(json.dumps([c.model_dump(mode="json") for c in cands])) > MAX_BYTES: cands.pop()
    import hashlib
    pfp = hashlib.sha256("|".join(sorted(c.fp.full for c in cands)).encode()).hexdigest()[:16]
    return PageObservation(nonce=nonce, path=raw["path"], title=raw["title"], candidates=cands, scanned=raw["scanned"], truncated=trunc, modal_open=raw["modal_open"], page_fp=pfp, nbytes=nb, ms=(time.perf_counter() - t0) * 1000)


# actionability at the instant of action (center point not covered; used by the validator / final gate)
_COVER_JS = r"""(el) => { const r=el.getBoundingClientRect(); if(!(r.width>0&&r.height>0)) return {covered:true, why:'zero-size'}; el.scrollIntoView({block:'center', inline:'center'});
  const r2=el.getBoundingClientRect(); const x=r2.x+r2.width/2, y=r2.y+r2.height/2; const top=document.elementFromPoint(x,y);
  return {covered: !(top===el || el.contains(top) || (top && top.contains(el) && top.tagName==='LABEL')), why: top? top.tagName.toLowerCase():'none'}; }"""


async def uncovered(page: Page, tag: str) -> tuple[bool, str]:
    loc = page.locator(f'[data-pilot-c="{tag}"]')
    if await loc.count() != 1: return False, "target missing"
    r = await loc.evaluate(_COVER_JS)
    return (not r["covered"]), r["why"]
