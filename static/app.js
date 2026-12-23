(function () {
  'use strict';

  let STATE = null;
  let uploadPages = []; // [{ name, kind: 'image'|'text'|'docx', b64, mime, text }]
  let lastOcrResult = null;
  let uploadTokens = [];
  let uncertainLineSet = new Set();
  let uncertainWordMap = {}; // lineNumber -> Set(lowercase word)
  let popCtx = null; // { scope: 'doc'|'upload', docId, idx }
  let editingDocId = null;
  let lastMcqPairs = [];

  const esc = (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#039;');

  function toast(msg, kind) {
    const host = document.getElementById('toasts');
    const el = document.createElement('div');
    el.className = 'toast ' + (kind || '');
    el.textContent = msg;
    host.appendChild(el);
    requestAnimationFrame(() => el.classList.add('show'));
    setTimeout(() => { el.classList.remove('show'); setTimeout(() => el.remove(), 220); }, 2700);
  }

  function compareOpts() {
    return {
      ngram_size: Number(document.getElementById('optNgram').value || 3),
      tfidf_weight: Number(document.getElementById('optTfidfWeight').value || 55) / 100,
      high_threshold: Number(document.getElementById('optHighThresh').value || 50),
      mod_threshold: Math.max(10, Math.round(Number(document.getElementById('optHighThresh').value || 50) * 0.5)),
      ignore_common: document.getElementById('optIgnoreCommon').checked,
    };
  }

  function optsQueryString() {
    const o = compareOpts();
    return `?ngram_size=${o.ngram_size}&tfidf_weight=${o.tfidf_weight}&high_threshold=${o.high_threshold}&mod_threshold=${o.mod_threshold}&ignore_common=${o.ignore_common ? 1 : 0}`;
  }

  function updateExportLinks() {
    const q = optsQueryString();
    document.getElementById('expCsvLink').href = '/api/export/csv' + q;
    document.getElementById('expHtmlLink').href = '/api/export/html' + q;
    document.getElementById('expJsonLink').href = '/api/export/json' + q;
  }

  async function api(url, method, body) {
    const opts = { method: method || 'GET', headers: { 'Content-Type': 'application/json' } };
    if (body !== undefined) opts.body = JSON.stringify(body);
    const res = await fetch(url, opts);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Request failed');
    return data;
  }

  function updateTextStats() {
    const txt = document.getElementById('newDocText').value;
    const words = txt.trim() ? txt.trim().split(/\s+/).length : 0;
    const lines = txt.trim() ? txt.split(/\r?\n/).filter((l) => l.trim()).length : 0;
    document.getElementById('textStats').textContent = `${words} words · ${lines} lines · ${txt.length} chars`;
    document.getElementById('lineCountBadge').textContent = lines;
  }

  function highlightText(text, phrases, sharedWords, mode) {
    if (mode === 'none') return esc(text);
    let out = esc(text);
    if (mode === 'phrases') {
      const unique = [...new Set((phrases || []).filter((p) => p.length >= 4))].sort((a, b) => b.length - a.length);
      unique.forEach((ph) => {
        const words = ph.split(/\s+/).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
        const rx = new RegExp(`\\b(${words.join('\\s+')})\\b`, 'gi');
        out = out.replace(rx, '<span class="hl-match">$1</span>');
      });
    } else if (mode === 'words') {
      const unique = [...new Set((sharedWords || []).filter((w) => w.length >= 4))].sort((a, b) => b.length - a.length);
      unique.forEach((w) => {
        const rx = new RegExp(`\\b(${w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})\\b`, 'gi');
        out = out.replace(rx, '<span class="hl-word">$1</span>');
      });
    }
    return out;
  }

  function renderTokens(container, tokens, docId, scope) {
    container.innerHTML = (tokens || []).map((t) => {
      if (t.token_type !== 'word') return t.text;
      const safe = esc(t.text);
      if (t.needs_approval && t.status === 'pending') {
        return `<span class="tok-flag" data-scope="${scope}" data-did="${docId}" data-idx="${t.index}" title="${esc(t.reason)}">${safe}</span>`;
      }
      if (t.status === 'approved') return `<span class="tok-ok">${safe}</span>`;
      if (t.status === 'illegible') return `<span class="tok-ill">${safe}</span>`;
      return safe;
    }).join('');
    container.querySelectorAll('.tok-flag').forEach((n) => {
      n.addEventListener('click', (e) => {
        e.stopPropagation();
        openPop(n.dataset.scope, n.dataset.did, Number(n.dataset.idx), n);
      });
    });
  }

  function renderAll() {
    if (!STATE) return;
    updateExportLinks();

    document.getElementById('kDocs').textContent = STATE.kpis.total_docs;
    document.getElementById('kPairs').textContent = STATE.kpis.total_pairs;
    document.getElementById('kHigh').textContent = STATE.kpis.high_risk_pairs;
    document.getElementById('kAvg').textContent = STATE.kpis.avg_similarity + '%';
    document.getElementById('highRiskBadge').textContent = STATE.kpis.high_risk_pairs;
    document.getElementById('sbOcrFlags').textContent = STATE.kpis.pending_ocr_flags;
    document.getElementById('sbDocBadge').textContent = STATE.kpis.total_docs;
    const totalW = STATE.documents.reduce((s, d) => s + (d.word_count || 0), 0);
    document.getElementById('sbTotalWords').textContent = totalW;

    const fb = document.getElementById('sbFlagBadge');
    if (STATE.kpis.pending_ocr_flags > 0) {
      fb.style.display = 'inline-block';
      fb.textContent = STATE.kpis.pending_ocr_flags;
    } else {
      fb.style.display = 'none';
    }

    // Heatmap
    const docs = STATE.documents;
    const pMap = {};
    STATE.pairs.forEach((p) => { pMap[p.pair_key] = p; });
    let hm = `<table class="hm-table"><thead><tr><th></th>${docs.map((d) => `<th title="${esc(d.title)}">${d.id}</th>`).join('')}</tr></thead><tbody>`;
    docs.forEach((a) => {
      hm += `<tr><th title="${esc(a.title)}">${a.id}</th>`;
      docs.forEach((b) => {
        if (a.id === b.id) { hm += `<td class="hm-diag">—</td>`; return; }
        const key = [a.id, b.id].sort().join('__');
        const p = pMap[key];
        const cls = p.risk === 'high' ? 'hm-high' : p.risk === 'moderate' ? 'hm-mod' : 'hm-low';
        hm += `<td class="hm-cell ${cls}" data-a="${a.id}" data-b="${b.id}" title="${esc(a.title)} vs ${esc(b.title)}">${p.combined_pct}%</td>`;
      });
      hm += `</tr>`;
    });
    hm += `</tbody></table>`;
    document.getElementById('heatmapWrap').innerHTML = hm;
    document.querySelectorAll('.hm-cell').forEach((c) => c.addEventListener('click', () => openDiff(c.dataset.a, c.dataset.b)));

    // Ranked pairs with search + risk filter
    const rf = document.getElementById('riskFilter').value;
    const pq = document.getElementById('pairSearch').value.trim().toLowerCase();
    const list = STATE.pairs.filter((p) => {
      if (rf !== 'all' && p.risk !== rf) return false;
      if (pq) {
        const hay = `${p.doc_a.title} ${p.doc_a.author} ${p.doc_b.title} ${p.doc_b.author} ${p.doc_a.id} ${p.doc_b.id}`.toLowerCase();
        if (!hay.includes(pq)) return false;
      }
      return true;
    });
    document.getElementById('pairList').innerHTML = list.length ? list.map((p) => {
      const badgeCls = p.decision === 'dismissed' ? 'r-dismissed' : `r-${p.risk}`;
      const badgeTxt = p.decision === 'dismissed' ? 'Dismissed' : (p.decision === 'flagged' ? 'Flagged' : p.risk);
      return `<div class="pair-card" data-a="${p.doc_a.id}" data-b="${p.doc_b.id}">
        <div class="pc-top"><span>${esc(p.doc_a.author)} ↔ ${esc(p.doc_b.author)}</span><span class="r-pill ${badgeCls}">${badgeTxt}</span></div>
        <div class="muted-sm" style="margin-bottom:4px">${p.doc_a.id}: ${esc(p.doc_a.title)} vs ${p.doc_b.id}: ${esc(p.doc_b.title)}</div>
        <div class="pc-sub"><span>Combined: <b>${p.combined_pct}%</b></span><span>TF-IDF: ${p.tfidf_pct}%</span><span>${p.ngram_size}-Gram: ${p.jaccard_pct}%</span></div>
      </div>`;
    }).join('') : `<p class="muted-sm">No matching document pairs.</p>`;
    document.querySelectorAll('.pair-card').forEach((el) => el.addEventListener('click', () => openDiff(el.dataset.a, el.dataset.b)));

    // Diff dropdowns
    const optsHtml = docs.map((d) => `<option value="${d.id}">${d.id} · ${esc(d.title)} (${esc(d.author)})</option>`).join('');
    const sa = document.getElementById('selDocA'), sb = document.getElementById('selDocB');
    const prevA = sa.value, prevB = sb.value;
    sa.innerHTML = optsHtml; sb.innerHTML = optsHtml;
    sa.value = prevA && docs.some((d) => d.id === prevA) ? prevA : (docs[0]?.id || '');
    sb.value = prevB && docs.some((d) => d.id === prevB) ? prevB : (docs[1]?.id || docs[0]?.id || '');

    // Library with Search / Filter / Sort
    const lq = document.getElementById('libSearch').value.trim().toLowerCase();
    const lf = document.getElementById('libFilter').value;
    const ls = document.getElementById('libSort').value;
    let filteredDocs = docs.filter((d) => {
      if (lf === 'flagged' && !d.ocr_summary.pending_count) return false;
      if (lf === 'ocr_image' && d.source_type !== 'ocr_image') return false;
      if (lf === 'text' && d.source_type === 'ocr_image') return false;
      if (lq) {
        const hay = `${d.id} ${d.title} ${d.author} ${d.text}`.toLowerCase();
        if (!hay.includes(lq)) return false;
      }
      return true;
    });
    if (ls === 'title') filteredDocs.sort((a, b) => a.title.localeCompare(b.title));
    else if (ls === 'words') filteredDocs.sort((a, b) => (b.word_count || 0) - (a.word_count || 0));
    else if (ls === 'flags') filteredDocs.sort((a, b) => (b.ocr_summary.pending_count || 0) - (a.ocr_summary.pending_count || 0));

    document.getElementById('docLibraryList').innerHTML = filteredDocs.length ? filteredDocs.map((d) => `
      <div class="doc-item">
        <div class="card-head" style="margin-bottom:4px">
          <div>
            <strong>${d.id}: ${esc(d.title)}</strong>
            <div class="mono-sm">by ${esc(d.author)} · ${d.word_count || 0} words · ${d.line_count || 1} lines · ${d.source_type === 'ocr_image' ? 'OCR' : 'Text'}</div>
          </div>
          <div class="doc-actions">
            <span class="r-pill ${d.ocr_summary.pending_count ? 'r-moderate' : 'r-low'}">${d.ocr_summary.pending_count ? d.ocr_summary.pending_count + ' flags' : 'Clean'}</span>
            ${d.ocr_summary.pending_count ? `<button class="btn-soft xs app-all-doc" data-id="${d.id}">Approve All</button>` : ''}
            <button class="btn-soft xs edit-doc" data-id="${d.id}">Edit</button>
            <a class="btn-soft xs" href="/api/export/document/${d.id}" style="text-decoration:none">↓ .txt</a>
            <button class="btn-soft xs del-doc" data-id="${d.id}" style="color:var(--crimson)">Delete</button>
          </div>
        </div>
        <p id="libTok_${d.id}"></p>
      </div>`).join('') : `<p class="muted-sm">No documents match your filter.</p>`;

    filteredDocs.forEach((d) => renderTokens(document.getElementById(`libTok_${d.id}`), d.tokens, d.id, 'doc'));
    document.querySelectorAll('.del-doc').forEach((b) => b.addEventListener('click', async () => {
      const res = await api(`/api/documents/${b.dataset.id}`, 'DELETE');
      STATE = res.state; renderAll(); toast('Document removed', '');
    }));
    document.querySelectorAll('.app-all-doc').forEach((b) => b.addEventListener('click', async () => {
      STATE = await api(`/api/documents/${b.dataset.id}/approve-all`, 'POST', compareOpts());
      renderAll(); toast('All pending OCR flags approved!', 'ok');
    }));
    document.querySelectorAll('.edit-doc').forEach((b) => b.addEventListener('click', () => openEditModal(b.dataset.id)));

    // Audit Log
    document.getElementById('auditLogList').innerHTML = STATE.audit_log.map((a) =>
      `<div class="audit-item"><span><strong>${esc(a.action)}</strong> — ${esc(a.details)}</span><span style="color:var(--muted)">${esc(a.created_at)}</span></div>`
    ).join('');
  }

  // ---- SIDE-BY-SIDE DIFF ----
  async function openDiff(idA, idB) {
    document.querySelector('[data-tab="diff"]').click();
    document.getElementById('selDocA').value = idA;
    document.getElementById('selDocB').value = idB;
    await runCompare();
  }

  async function runCompare() {
    const a = document.getElementById('selDocA').value;
    const b = document.getElementById('selDocB').value;
    if (!a || !b || a === b) { toast('Select two different documents', 'warn'); return; }
    const p = await api('/api/compare/pair', 'POST', { doc_a_id: a, doc_b_id: b, ...compareOpts() });
    const dec = STATE.decisions[p.pair_key];
    const mode = document.getElementById('hlMode').value;

    document.getElementById('diffOutput').innerHTML = `
      <div class="card">
        <div class="card-head">
          <div>
            <h3>${esc(p.doc_a.title)} <span style="color:var(--muted)">vs</span> ${esc(p.doc_b.title)}</h3>
            <p class="muted-sm">${esc(p.doc_a.author)} (${p.word_count_a}w) ↔ ${esc(p.doc_b.author)} (${p.word_count_b}w) · ${p.shared_phrases.length} shared ${p.ngram_size}-gram phrases · Status: <strong>${dec ? dec.status.toUpperCase() : 'OPEN'}</strong></p>
          </div>
          <span class="r-pill r-${p.risk}">${p.risk} risk</span>
        </div>

        <div class="decision-bar no-print">
          <input type="text" id="decNoteInput" value="${esc(dec ? dec.note : '')}" placeholder="Add reviewer note (e.g., 'Copied para 2', 'Allowed template wording')…" />
          <button class="btn-soft sm" id="dismissBtn">Dismiss False Positive</button>
          <button class="btn-crimson sm" id="flagBtn">Flag for Review</button>
          <button class="btn-soft sm" id="copySummaryBtn">📋 Copy Summary</button>
        </div>

        <div class="diff-meters">
          <div class="m-box"><div class="m-top"><span>Combined Similarity</span><strong>${p.combined_pct}%</strong></div><div class="m-track"><div class="m-fill mf-comb" style="width:${p.combined_pct}%"></div></div></div>
          <div class="m-box"><div class="m-top"><span>TF-IDF Meaning (${Math.round(p.tfidf_weight * 100)}%)</span><strong>${p.tfidf_pct}%</strong></div><div class="m-track"><div class="m-fill mf-tf" style="width:${p.tfidf_pct}%"></div></div></div>
          <div class="m-box"><div class="m-top"><span>${p.ngram_size}-Gram Exact (${Math.round((1 - p.tfidf_weight) * 100)}%)</span><strong>${p.jaccard_pct}%</strong></div><div class="m-track"><div class="m-fill mf-jac" style="width:${p.jaccard_pct}%"></div></div></div>
        </div>

        ${p.shared_phrases.length ? `<div class="phrase-chips">${p.shared_phrases.slice(0, 18).map((ph) => `<span class="p-chip">${esc(ph)}</span>`).join('')}</div>` : ''}

        <div class="diff-cols">
          <div class="diff-box"><h4><span>${esc(p.doc_a.title)}</span><small class="mono-sm">${esc(p.doc_a.author)}</small></h4>${highlightText(p.text_a, p.shared_phrases, p.shared_words, mode)}</div>
          <div class="diff-box"><h4><span>${esc(p.doc_b.title)}</span><small class="mono-sm">${esc(p.doc_b.author)}</small></h4>${highlightText(p.text_b, p.shared_phrases, p.shared_words, mode)}</div>
        </div>
        ${p.matching_sentences.length ? `<h3 style="margin:14px 0 8px">Top Matched Sentence Pairs</h3>` + p.matching_sentences.map((m) =>
          `<div class="sent-row"><strong>${m.similarity_pct}% match</strong><br><b>A:</b> ${esc(m.sentence_a)}<br><b>B:</b> ${esc(m.sentence_b)}</div>`
        ).join('') : `<p class="muted-sm" style="margin-top:12px">No high-overlap sentence pairs detected.</p>`}
      </div>`;

    document.getElementById('dismissBtn').addEventListener('click', async () => {
      STATE = await api('/api/decisions', 'POST', { pair_key: p.pair_key, status: 'dismissed', note: document.getElementById('decNoteInput').value.trim() || 'Reviewed false positive', ...compareOpts() });
      renderAll(); toast('Marked Dismissed in SQLite', 'ok'); runCompare();
    });
    document.getElementById('flagBtn').addEventListener('click', async () => {
      STATE = await api('/api/decisions', 'POST', { pair_key: p.pair_key, status: 'flagged', note: document.getElementById('decNoteInput').value.trim() || 'Scheduled for viva review', ...compareOpts() });
      renderAll(); toast('Flagged for review in SQLite!', 'warn'); runCompare();
    });
    document.getElementById('copySummaryBtn').addEventListener('click', () => {
      const txt = `PlagGuard Report\n${p.doc_a.title} (${p.doc_a.author}) vs ${p.doc_b.title} (${p.doc_b.author})\nCombined: ${p.combined_pct}% | TF-IDF: ${p.tfidf_pct}% | ${p.ngram_size}-Gram: ${p.jaccard_pct}% | Risk: ${p.risk.toUpperCase()}\nShared Phrases: ${p.shared_phrases.slice(0, 8).join('; ')}`;
      navigator.clipboard.writeText(txt).then(() => toast('Report summary copied!', 'ok'));
    });
  }

  // ---- LINE-BY-LINE EDITOR (FIX MISPLACED WORDS ABOVE/BELOW IN ONE CLICK!) ----
  function renderLineEditor() {
    const raw = document.getElementById('newDocText').value;
    const lines = raw.split(/\r?\n/);
    const host = document.getElementById('lineEditorList');
    if (!raw.trim()) {
      host.innerHTML = `<p class="muted-sm">No lines yet. Upload an image or paste text to inspect line by line.</p>`;
      return;
    }

    host.innerHTML = lines.map((ln, idx) => {
      const hasWarn = uncertainLineSet.has(idx + 1);
      const words = ln.trim() ? ln.trim().split(/\s+/) : [];
      const uSet = uncertainWordMap[idx + 1] || new Set();
      const chips = words.map((w, wi) => {
        const upBtn = idx > 0 ? `<button type="button" class="mv-btn" data-li="${idx}" data-wi="${wi}" data-dir="-1" title="Move word UP to line ${idx}">↑</button>` : '';
        const dnBtn = idx < lines.length - 1 ? `<button type="button" class="mv-btn" data-li="${idx}" data-wi="${wi}" data-dir="1" title="Move word DOWN to line ${idx + 2}">↓</button>` : '';
        const isUnc = uSet.has(w.toLowerCase()) || uSet.has(w.replace(/[^a-zA-Z0-9]/g, '').toLowerCase());
        return `<span class="wchip${isUnc ? ' unc' : ''}"${isUnc ? ' title="Borderline line position — verify above/below"' : ''}>${esc(w)} ${upBtn}${dnBtn}</span>`;
      }).join('');
      return `<div class="line-row ${hasWarn ? 'has-warn' : ''}">
        <div class="lr-top">
          <span class="line-num">L${String(idx + 1).padStart(2, '0')}</span>
          <input type="text" class="lr-input" data-li="${idx}" value="${esc(ln)}" />
        </div>
        ${chips ? `<div class="lr-chips">${chips}</div>` : ''}
      </div>`;
    }).join('');

    host.querySelectorAll('.lr-input').forEach((inp) => {
      inp.addEventListener('change', () => {
        const arr = document.getElementById('newDocText').value.split(/\r?\n/);
        arr[Number(inp.dataset.li)] = inp.value;
        document.getElementById('newDocText').value = arr.join('\n');
        updateTextStats();
        renderLineEditor();
      });
    });

    host.querySelectorAll('.mv-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const li = Number(btn.dataset.li);
        const wi = Number(btn.dataset.wi);
        const dir = Number(btn.dataset.dir);
        const target = li + dir;
        const arr = document.getElementById('newDocText').value.split(/\r?\n/);
        if (target < 0 || target >= arr.length) return;
        const srcWords = arr[li].trim().split(/\s+/).filter(Boolean);
        const moved = srcWords.splice(wi, 1)[0];
        arr[li] = srcWords.join(' ');
        // When moving UP, append to end of previous line; when moving DOWN, prepend to start of next line!
        const dstWords = arr[target].trim() ? arr[target].trim().split(/\s+/) : [];
        if (dir < 0) dstWords.push(moved);
        else dstWords.unshift(moved);
        arr[target] = dstWords.join(' ');
        document.getElementById('newDocText').value = arr.join('\n');
        updateTextStats();
        renderLineEditor();
        toast(`Moved "${moved}" ${dir < 0 ? '↑ up' : '↓ down'} to Line ${target + 1}`, 'ok');
      });
    });
  }

  function renderDiagnostics(res) {
    const d = res.diagnostics || {};
    document.getElementById('dSkew').textContent = (d.skew_angle_deg != null ? d.skew_angle_deg : 0) + '°';
    document.getElementById('dPasses').textContent = d.passes_run != null ? d.passes_run : 0;
    document.getElementById('dRealigned').textContent = d.words_realigned != null ? d.words_realigned : 0;
    document.getElementById('dMerged').textContent = d.rows_merged != null ? d.rows_merged : 0;
    document.getElementById('dCols').textContent = d.columns_detected != null ? d.columns_detected : 1;
    document.getElementById('dUncertain').textContent = (res.uncertain_words || []).length;

    const pill = document.getElementById('diagStatusPill');
    if ((res.uncertain_words || []).length > 0) {
      pill.className = 'r-pill r-moderate';
      pill.textContent = `${res.uncertain_words.length} to check`;
    } else {
      pill.className = 'r-pill r-low';
      pill.textContent = 'Verified';
    }

    const logBox = document.getElementById('realignLogBox');
    const log = d.realignment_log || [];
    if (log.length) {
      logBox.style.display = 'block';
      logBox.innerHTML = `<strong>Auto-Fixed Misplaced Words (${d.words_realigned}):</strong>` +
        log.map((item) => `<div>• "${esc(item.word)}" moved ${item.direction === 'up' ? '↑' : '↓'} L${item.from_line} → L${item.to_line}</div>`).join('');
    } else if (d.passes_run) {
      logBox.style.display = 'block';
      logBox.innerHTML = `<div>✓ All ${d.total_words || 0} words verified aligned across ${d.passes_run} pass(es) — no misplaced rows detected.</div>`;
    } else {
      logBox.style.display = 'none';
    }

    // Raw comparison tab
    const rawBtn = document.getElementById('rawCompareBtn');
    if (res.raw_lines && res.raw_lines.length) {
      rawBtn.style.display = 'inline-flex';
      document.getElementById('compareVerifiedPre').textContent = res.text || '';
      document.getElementById('compareRawPre').textContent = res.raw_lines.join('\n');
    } else {
      rawBtn.style.display = 'none';
    }
  }

  function renderPageStrip() {
    const strip = document.getElementById('pageStrip');
    if (!uploadPages.length) {
      strip.style.display = 'none';
      document.getElementById('docImgPreview').style.display = 'none';
      document.getElementById('docDropMsg').style.display = 'block';
      return;
    }
    strip.style.display = 'flex';
    strip.innerHTML = uploadPages.map((pg, i) => `
      <span class="page-chip">${pg.kind === 'image' ? '🖼' : '📄'} ${esc(pg.name)} <button type="button" data-pi="${i}" title="Remove">×</button></span>
    `).join('');
    strip.querySelectorAll('button').forEach((b) => b.addEventListener('click', () => {
      uploadPages.splice(Number(b.dataset.pi), 1);
      const lastImg = [...uploadPages].reverse().find((x) => x.kind === 'image');
      if (lastImg) document.getElementById('docImgPreview').src = lastImg.b64;
      renderPageStrip();
    }));
  }

  async function runOcrForAllPages(forceOnlyText) {
    const status = document.getElementById('ocrStatus');
    const mode = document.getElementById('ocrMode').value;
    const contrast = document.getElementById('ocrContrast').value;
    const maxPasses = Number(document.getElementById('ocrPasses').value || 4);
    const confThresh = Number(document.getElementById('ocrConfThresh').value || 72) / 100;
    const apiKey = document.getElementById('geminiKey').value.trim();
    const mergeMode = document.getElementById('uploadMergeMode').value;

    if (forceOnlyText || !uploadPages.length) {
      status.textContent = 'Scanning flags…';
      const res = await api('/api/ocr/extract', 'POST', {
        text: document.getElementById('newDocText').value,
        confidence_threshold: confThresh,
      });
      uploadTokens = res.tokens;
      document.getElementById('flagCountBadge').textContent = res.summary.pending_count;
      renderTokens(document.getElementById('uploadFlagBox'), uploadTokens, 'upload', 'upload');
      status.textContent = `✓ ${res.summary.total_words} words · ${res.summary.pending_count} flags`;
      updateTextStats();
      renderLineEditor();
      return;
    }

    status.textContent = `Processing ${uploadPages.length} file(s)…`;
    const combinedTexts = [];
    let aggDiag = { skew_angle_deg: 0, passes_run: 0, words_realigned: 0, rows_merged: 0, columns_detected: 1, total_words: 0, realignment_log: [] };
    let allRaw = [];
    let allUncertain = [];
    let lastEngine = '';

    for (let i = 0; i < uploadPages.length; i++) {
      const pg = uploadPages[i];
      if (pg.kind === 'image') {
        const res = await api('/api/ocr/extract', 'POST', {
          image_base64: pg.b64,
          mime_type: pg.mime,
          api_key: apiKey,
          mode,
          contrast,
          max_passes: maxPasses,
          confidence_threshold: confThresh,
        });
        pg.text = res.text || '';
        lastEngine = res.engine || 'ocr';
        lastOcrResult = res;
        const d = res.diagnostics || {};
        aggDiag.skew_angle_deg = d.skew_angle_deg || aggDiag.skew_angle_deg;
        aggDiag.passes_run = Math.max(aggDiag.passes_run, d.passes_run || 0);
        aggDiag.words_realigned += d.words_realigned || 0;
        aggDiag.rows_merged += d.rows_merged || 0;
        aggDiag.columns_detected = Math.max(aggDiag.columns_detected, d.columns_detected || 1);
        aggDiag.total_words += d.total_words || 0;
        aggDiag.realignment_log = aggDiag.realignment_log.concat(d.realignment_log || []);
        allRaw = allRaw.concat(res.raw_lines || []);
        allUncertain = allUncertain.concat(res.uncertain_words || []);
      }
      if (pg.text) combinedTexts.push(pg.text);
    }

    const finalText = combinedTexts.join('\n\n').trim();
    const ta = document.getElementById('newDocText');
    ta.value = finalText;

    uncertainLineSet = new Set(allUncertain.map((u) => Number(u.line)));
    uncertainWordMap = {};
    allUncertain.forEach((u) => {
      const ln = Number(u.line);
      if (!uncertainWordMap[ln]) uncertainWordMap[ln] = new Set();
      uncertainWordMap[ln].add(String(u.word || '').toLowerCase());
    });
    const tokRes = await api('/api/ocr/extract', 'POST', { text: ta.value, confidence_threshold: confThresh });
    uploadTokens = tokRes.tokens;
    document.getElementById('flagCountBadge').textContent = tokRes.summary.pending_count;
    renderTokens(document.getElementById('uploadFlagBox'), uploadTokens, 'upload', 'upload');
    renderDiagnostics({ diagnostics: aggDiag, uncertain_words: allUncertain, raw_lines: allRaw, text: ta.value });
    updateTextStats();
    renderLineEditor();
    status.textContent = `✓ ${lastEngine || 'text'} · ${tokRes.summary.total_words} words · ${aggDiag.words_realigned} realigned`;
    toast(`Verified ${uploadPages.length} file(s) (${aggDiag.words_realigned} word(s) realigned)`, 'ok');
  }

  async function handleFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    if (document.getElementById('uploadMergeMode').value === 'replace') {
      uploadPages = [];
    }
    for (const f of files) {
      if (!document.getElementById('newDocTitle').value) {
        document.getElementById('newDocTitle').value = f.name.replace(/\.[^.]+$/, '');
      }
      const lower = f.name.toLowerCase();
      if (f.type.startsWith('image/')) {
        const b64 = await new Promise((res) => { const r = new FileReader(); r.onload = () => res(r.result); r.readAsDataURL(f); });
        uploadPages.push({ name: f.name, kind: 'image', b64, mime: f.type, text: '' });
        document.getElementById('docImgPreview').src = b64;
        document.getElementById('docImgPreview').style.display = 'block';
        document.getElementById('docDropMsg').style.display = 'none';
      } else if (lower.endsWith('.docx')) {
        const b64 = await new Promise((res) => { const r = new FileReader(); r.onload = () => res(r.result); r.readAsDataURL(f); });
        const dx = await api('/api/extract/docx', 'POST', { file_base64: b64 });
        uploadPages.push({ name: f.name, kind: 'docx', b64: '', mime: '', text: dx.text || '' });
      } else {
        const txt = await new Promise((res) => { const r = new FileReader(); r.onload = () => res(r.result); r.readAsText(f); });
        uploadPages.push({ name: f.name, kind: 'text', b64: '', mime: '', text: txt || '' });
      }
    }
    renderPageStrip();
    await runOcrForAllPages(false);
  }

  // ---- POPOVER ----
  function openPop(scope, docId, idx, el) {
    let tok = null;
    if (scope === 'upload') tok = uploadTokens.find((t) => t.index === idx);
    else {
      const doc = STATE.documents.find((d) => d.id === docId);
      tok = doc && doc.tokens.find((t) => t.index === idx);
    }
    if (!tok) return;
    popCtx = { scope, docId, idx };
    document.getElementById('popReason').textContent = `${tok.reason || 'Low confidence word'} (${Math.round(tok.confidence * 100)}%)`;
    document.getElementById('popInput').value = tok.text;
    const sugs = document.getElementById('popSugs');
    sugs.innerHTML = (tok.suggestions || []).map((s) => `<button class="pop-sug" data-v="${esc(s)}">${esc(s)}</button>`).join('');
    sugs.querySelectorAll('.pop-sug').forEach((b) => b.addEventListener('click', () => {
      if (b.dataset.v === 'Mark Illegible') applyPop('illegible');
      else { document.getElementById('popInput').value = b.dataset.v; applyPop('approve'); }
    }));
    const p = document.getElementById('wordPop');
    p.style.display = 'block';
    const r = el.getBoundingClientRect();
    p.style.left = Math.min(window.innerWidth - 304, Math.max(12, r.left)) + 'px';
    p.style.top = Math.min(window.innerHeight - 210, r.bottom + 8) + 'px';
  }
  function closePop() { document.getElementById('wordPop').style.display = 'none'; popCtx = null; }
  async function applyPop(action) {
    if (!popCtx) return;
    const newVal = document.getElementById('popInput').value.trim();
    if (popCtx.scope === 'upload') {
      const tok = uploadTokens.find((t) => t.index === popCtx.idx);
      if (tok) {
        if (action === 'approve' && newVal) tok.text = newVal;
        tok.status = action === 'illegible' ? 'illegible' : 'approved';
        tok.needs_approval = false;
        tok.flagged = false;
        const rebuilt = uploadTokens.map((t) => t.text).join('');
        document.getElementById('newDocText').value = rebuilt;
        renderTokens(document.getElementById('uploadFlagBox'), uploadTokens, 'upload', 'upload');
        document.getElementById('flagCountBadge').textContent = uploadTokens.filter((t) => t.needs_approval && t.status === 'pending').length;
        updateTextStats();
        renderLineEditor();
      }
      closePop(); toast('Word updated in draft!', 'ok');
    } else {
      STATE = await api(`/api/documents/${popCtx.docId}/tokens/${popCtx.idx}`, 'POST', { action, text: newVal, ...compareOpts() });
      closePop(); renderAll(); toast('OCR fix saved & similarity recalculated!', 'ok');
    }
  }

  // ---- EDIT DOCUMENT MODAL ----
  function openEditModal(did) {
    const d = STATE.documents.find((x) => x.id === did);
    if (!d) return;
    editingDocId = did;
    document.getElementById('editModalTitle').textContent = `Edit ${d.id} — ${d.title}`;
    document.getElementById('editDocTitle').value = d.title;
    document.getElementById('editDocAuthor').value = d.author;
    document.getElementById('editDocText').value = d.text;
    document.getElementById('editModal').style.display = 'flex';
  }
  function closeEditModal() { document.getElementById('editModal').style.display = 'none'; editingDocId = null; }

  // ---- MCQ ----
  async function runMcq() {
    const key = document.getElementById('mcqKeyInput').value.split(',').map((x) => x.trim()).filter(Boolean);
    const students = document.getElementById('mcqRowsInput').value.split('\n').map((ln) => ln.trim()).filter(Boolean).map((ln) => {
      const [name, rest] = ln.split(':');
      return { name: (name || 'Student').trim(), answers: (rest || '').split(',').map((x) => x.trim()) };
    });
    const res = await api('/api/compare/mcq', 'POST', { answer_key: key, students });
    lastMcqPairs = res.pairs || [];
    document.getElementById('mcqResults').innerHTML = `<table class="mcq-table">
      <thead><tr><th>Student Pair</th><th>Shared WRONG Answers</th><th>Overlap %</th><th>Risk</th><th>Matched Wrong Qs</th></tr></thead>
      <tbody>${lastMcqPairs.map((p) => `<tr>
        <td><strong>${esc(p.student_a)} ↔ ${esc(p.student_b)}</strong></td>
        <td>${p.shared_wrong_count}</td>
        <td>${p.wrong_overlap_pct}%</td>
        <td><span class="r-pill r-${p.risk}">${p.risk}</span></td>
        <td class="mono-sm">${p.shared_wrong.map((w) => `Q${w.q} ("${w.picked}" vs key "${w.correct}")`).join(', ') || '—'}</td>
      </tr>`).join('')}</tbody></table>`;
  }

  // ---- SAVE UPLOADED DOC ----
  async function saveUploadedDoc() {
    try {
      const text = document.getElementById('newDocText').value.trim();
      if (!text) { toast('Upload a file or paste text first', 'warn'); return; }
      const res = await api('/api/documents', 'POST', {
        title: document.getElementById('newDocTitle').value || 'Uploaded Document',
        author: document.getElementById('newDocAuthor').value || 'Student',
        text,
        source_type: uploadPages.some((p) => p.kind === 'image') ? 'ocr_image' : 'text',
        ...compareOpts(),
      });
      STATE = res.state;
      renderAll();
      document.querySelector('[data-tab="matrix"]').click();
      toast(`Saved ${res.created.id} & compared against all docs!`, 'ok');
    } catch (e) { toast(e.message, 'warn'); }
  }

  // ---- WIRE EVENTS ----
  document.querySelectorAll('.tab').forEach((t) => t.addEventListener('click', () => {
    document.querySelectorAll('.tab').forEach((x) => x.classList.remove('active'));
    document.querySelectorAll('.panel').forEach((x) => x.classList.remove('active'));
    t.classList.add('active');
    document.getElementById('tab-' + t.dataset.tab).classList.add('active');
    closePop();
    if (t.dataset.tab === 'diff' && !document.getElementById('diffOutput').innerHTML) runCompare();
    if (t.dataset.tab === 'mcq' && !document.getElementById('mcqResults').innerHTML) runMcq();
  }));

  document.querySelectorAll('.subtab').forEach((st) => st.addEventListener('click', () => {
    document.querySelectorAll('.subtab').forEach((x) => x.classList.remove('active'));
    document.querySelectorAll('.subpanel').forEach((x) => x.classList.remove('active'));
    st.classList.add('active');
    document.getElementById('sub-' + st.dataset.sub).classList.add('active');
    if (st.dataset.sub === 'lines') renderLineEditor();
    if (st.dataset.sub === 'flags' && !uploadTokens.length && document.getElementById('newDocText').value.trim()) runOcrForAllPages(true);
  }));

  document.getElementById('toggleKeyBtn').addEventListener('click', () => {
    const inp = document.getElementById('geminiKey');
    inp.type = inp.type === 'password' ? 'text' : 'password';
  });

  document.getElementById('ocrConfThresh').addEventListener('input', (e) => {
    document.getElementById('ocrConfLabel').textContent = e.target.value + '%';
  });
  document.getElementById('optTfidfWeight').addEventListener('input', (e) => {
    const w = Number(e.target.value);
    document.getElementById('optWeightLabel').textContent = `${w}% / ${100 - w}%`;
  });
  document.getElementById('optHighThresh').addEventListener('input', (e) => {
    document.getElementById('optHighLabel').textContent = e.target.value + '%';
  });
  document.getElementById('applyCompareOptsBtn').addEventListener('click', async () => {
    STATE = await api('/api/state' + optsQueryString());
    renderAll(); toast('Recalculated all pairs with new weights!', 'ok');
  });

  document.getElementById('riskFilter').addEventListener('change', renderAll);
  document.getElementById('pairSearch').addEventListener('input', renderAll);
  document.getElementById('libSearch').addEventListener('input', renderAll);
  document.getElementById('libFilter').addEventListener('change', renderAll);
  document.getElementById('libSort').addEventListener('change', renderAll);

  document.getElementById('runCompareBtn').addEventListener('click', runCompare);
  document.getElementById('hlMode').addEventListener('change', runCompare);
  document.getElementById('swapDocsBtn').addEventListener('click', () => {
    const a = document.getElementById('selDocA'), b = document.getElementById('selDocB');
    const tmp = a.value; a.value = b.value; b.value = tmp;
    runCompare();
  });

  document.getElementById('resetBtn').addEventListener('click', async () => {
    STATE = await api('/api/reset', 'POST', compareOpts());
    renderAll(); toast('Demo database reset', '');
  });

  // Upload & Dropzone
  const dz = document.getElementById('docDropzone');
  dz.addEventListener('dragover', (e) => { e.preventDefault(); dz.classList.add('drag'); });
  dz.addEventListener('dragleave', () => dz.classList.remove('drag'));
  dz.addEventListener('drop', (e) => { e.preventDefault(); dz.classList.remove('drag'); handleFiles(e.dataTransfer.files); });
  document.getElementById('docFileInput').addEventListener('change', (e) => { handleFiles(e.target.files); e.target.value = ''; });
  document.getElementById('addMoreBtn').addEventListener('click', () => document.getElementById('docFileInput').click());
  document.getElementById('rerunOcrBtn').addEventListener('click', () => runOcrForAllPages(false));
  document.getElementById('previewFlagsBtn').addEventListener('click', () => {
    runOcrForAllPages(true);
    document.querySelector('[data-sub="flags"]').click();
  });
  document.getElementById('recheckUploadFlagsBtn').addEventListener('click', () => runOcrForAllPages(true));
  document.getElementById('newDocText').addEventListener('input', updateTextStats);

  document.getElementById('cleanSpacingBtn').addEventListener('click', () => {
    const ta = document.getElementById('newDocText');
    ta.value = ta.value.split(/\r?\n/).map((ln) => ln.replace(/[ \t]{2,}/g, ' ').trim()).join('\n').replace(/\n{3,}/g, '\n\n').trim();
    updateTextStats(); renderLineEditor(); toast('Cleaned extra spaces (lines preserved)', 'ok');
  });
  document.getElementById('copyTextBtn').addEventListener('click', () => {
    navigator.clipboard.writeText(document.getElementById('newDocText').value).then(() => toast('Text copied!', 'ok'));
  });
  document.getElementById('downloadTxtBtn').addEventListener('click', () => {
    const title = (document.getElementById('newDocTitle').value || 'extracted_text').replace(/[^a-zA-Z0-9_-]+/g, '_');
    const blob = new Blob([document.getElementById('newDocText').value], { type: 'text/plain;charset=utf-8' });
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = title + '.txt'; a.click();
  });
  document.getElementById('clearUploadBtn').addEventListener('click', () => {
    uploadPages = []; uploadTokens = []; uncertainLineSet.clear(); uncertainWordMap = {}; lastOcrResult = null;
    document.getElementById('newDocTitle').value = '';
    document.getElementById('newDocAuthor').value = '';
    document.getElementById('newDocText').value = '';
    document.getElementById('ocrStatus').textContent = 'Ready';
    document.getElementById('flagCountBadge').textContent = '0';
    document.getElementById('realignLogBox').style.display = 'none';
    document.getElementById('diagStatusPill').textContent = 'Idle';
    document.getElementById('diagStatusPill').className = 'r-pill r-low';
    ['dSkew', 'dPasses', 'dRealigned', 'dMerged', 'dCols', 'dUncertain'].forEach((id) => {
      document.getElementById(id).textContent = id === 'dSkew' ? '0.0°' : (id === 'dCols' ? '1' : '0');
    });
    renderPageStrip(); updateTextStats(); renderLineEditor();
  });

  document.getElementById('saveDocBtn').addEventListener('click', saveUploadedDoc);
  document.getElementById('saveDocTopBtn').addEventListener('click', saveUploadedDoc);

  // MCQ
  document.getElementById('runMcqBtn').addEventListener('click', runMcq);
  document.getElementById('mcqCsvInput').addEventListener('change', (e) => {
    const f = e.target.files[0]; if (!f) return;
    const r = new FileReader();
    r.onload = () => {
      const lines = String(r.result).split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
      if (!lines.length) return;
      // Accept CSV format: Name,A,B,C... or Key,A,B,C...
      const out = [];
      lines.forEach((ln) => {
        const cols = ln.split(',').map((c) => c.trim());
        if (cols[0].toLowerCase() === 'key' || cols[0].toLowerCase() === 'answer key') {
          document.getElementById('mcqKeyInput').value = cols.slice(1).join(', ');
        } else if (cols[0].toLowerCase() !== 'name' && cols[0].toLowerCase() !== 'student') {
          out.push(`${cols[0]}: ${cols.slice(1).join(', ')}`);
        }
      });
      if (out.length) document.getElementById('mcqRowsInput').value = out.join('\n');
      runMcq(); toast('Imported MCQ CSV!', 'ok');
    };
    r.readAsText(f);
  });
  document.getElementById('exportMcqCsvBtn').addEventListener('click', () => {
    if (!lastMcqPairs.length) { toast('Run detection first', 'warn'); return; }
    const rows = [['Student A', 'Student B', 'Shared Wrong', 'Overlap %', 'Risk']];
    lastMcqPairs.forEach((p) => rows.push([p.student_a, p.student_b, p.shared_wrong_count, p.wrong_overlap_pct, p.risk]));
    const blob = new Blob([rows.map((r) => r.join(',')).join('\n')], { type: 'text/csv;charset=utf-8' });
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = 'mcq_collusion.csv'; a.click();
  });

  // Popover & Edit Modal
  document.getElementById('popClose').addEventListener('click', closePop);
  document.getElementById('popApprove').addEventListener('click', () => applyPop('approve'));
  document.getElementById('popKeep').addEventListener('click', () => applyPop('keep'));
  document.getElementById('popIll').addEventListener('click', () => applyPop('illegible'));
  document.addEventListener('click', (e) => {
    const p = document.getElementById('wordPop');
    if (p.style.display === 'block' && !p.contains(e.target) && !e.target.classList.contains('tok-flag')) closePop();
  });

  document.getElementById('editCloseBtn').addEventListener('click', closeEditModal);
  document.getElementById('editCancelBtn').addEventListener('click', closeEditModal);
  document.getElementById('editSaveBtn').addEventListener('click', async () => {
    if (!editingDocId) return;
    try {
      const res = await api(`/api/documents/${editingDocId}`, 'PUT', {
        title: document.getElementById('editDocTitle').value,
        author: document.getElementById('editDocAuthor').value,
        text: document.getElementById('editDocText').value,
        ...compareOpts(),
      });
      STATE = res.state; closeEditModal(); renderAll(); toast('Document updated & all pairs recalculated!', 'ok');
    } catch (e) { toast(e.message, 'warn'); }
  });

  async function init() {
    try {
      STATE = await api('/api/state' + optsQueryString());
      renderAll();
      updateTextStats();
      const wantTab = new URLSearchParams(window.location.search).get('tab');
      if (wantTab) {
        const btn = document.querySelector(`[data-tab="${wantTab}"]`);
        if (btn) btn.click();
      }
    } catch {
      document.getElementById('apiPill').textContent = '● API Offline';
      toast('Start with: python server.py', 'warn');
    }
  }
  init();
})();
