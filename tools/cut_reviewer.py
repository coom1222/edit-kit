#!/usr/bin/env python3
"""
Reusable Local Cut Reviewer (Step 3.5 — Digital Liberation Previewer).

Serves any project folder containing:
  - 01_source/original.mp4
  - 03_edit/cuts.json
  - 02_subtitle/transcript.json (optional, for live synced subtitle overlay)

Features:
  - Zero-dependency Python stdlib HTTP server with full HTTP 206 Range seeking
  - Instant jump to any cut, +/-5s context check, +/-0.5s boundary nudge
  - Seamless "Play Selected Sequence" rough-cut preview (no FFmpeg rendering needed)
  - Direct save back to cuts.json + 1-click DaVinci Resolve FCPXML export
  - Subtitle correction tab: edit sentences and speakers, replace a term everywhere
  - make_server(backend) lets another tool (edit_kit) supply the project data
"""

from __future__ import annotations

import argparse
import html
import json
import mimetypes
import os
import re
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Cut Reviewer — 풀 영상 컷 검수기</title>
<style>
  :root {
    --bg: #0d1117;
    --panel: #161b22;
    --panel2: #1f2630;
    --border: #30363d;
    --text: #e6edf3;
    --muted: #8b949e;
    --accent: #58a6ff;
    --green: #3fb950;
    --amber: #d29922;
    --red: #f85149;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", "Noto Sans KR", sans-serif;
    height: 100vh;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 10px 16px;
    background: var(--panel);
    border-bottom: 1px solid var(--border);
    gap: 12px;
    flex-shrink: 0;
  }
  .title-wrap { display: flex; align-items: center; gap: 12px; min-width: 0; }
  .title-wrap h1 { font-size: 15px; margin: 0; white-space: nowrap; }
  .stats-pill {
    font-size: 12px;
    color: var(--green);
    background: rgba(63, 185, 80, 0.12);
    border: 1px solid rgba(63, 185, 80, 0.35);
    padding: 4px 10px;
    border-radius: 999px;
    white-space: nowrap;
  }
  .actions { display: flex; align-items: center; gap: 8px; }
  button {
    background: var(--panel2);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 6px 11px;
    font-size: 12.5px;
    cursor: pointer;
    transition: background 0.15s, border-color 0.15s;
  }
  button:hover { background: #293240; border-color: #4b5563; }
  button.primary { background: #238636; border-color: #2ea043; font-weight: 600; }
  button.primary:hover { background: #2ea043; }
  button.accent { background: #1f6feb; border-color: #388bfd; font-weight: 600; }
  button.accent:hover { background: #388bfd; }
  button.active { background: #d29922; color: #0d1117; border-color: #e3b341; font-weight: 700; }
  button.sm { padding: 4px 8px; font-size: 11.5px; }

  main {
    display: grid;
    grid-template-columns: minmax(0, 1.35fr) minmax(360px, 0.95fr);
    flex: 1;
    min-height: 0;
  }
  .player-pane {
    display: flex;
    flex-direction: column;
    padding: 14px 16px;
    gap: 10px;
    border-right: 1px solid var(--border);
    min-height: 0;
    overflow-y: auto;
  }
  .video-box {
    position: relative;
    background: #000;
    border-radius: 8px;
    overflow: hidden;
    border: 1px solid var(--border);
    aspect-ratio: 16 / 9;
    width: 100%;
    flex-shrink: 0;
  }
  video { width: 100%; height: 100%; display: block; background: #000; }
  .sub-overlay {
    position: absolute;
    left: 5%;
    right: 5%;
    bottom: 48px;
    text-align: center;
    pointer-events: none;
  }
  .sub-overlay span {
    display: inline-block;
    background: rgba(0, 0, 0, 0.78);
    color: #fff;
    padding: 5px 12px;
    border-radius: 5px;
    font-size: 15px;
    line-height: 1.4;
    max-width: 92%;
  }
  .mode-badge {
    position: absolute;
    top: 10px;
    left: 10px;
    background: rgba(13, 17, 23, 0.85);
    border: 1px solid var(--border);
    padding: 4px 9px;
    border-radius: 6px;
    font-size: 12px;
    font-weight: 600;
    color: var(--accent);
    pointer-events: none;
  }

  /* 61-minute visual timeline bar */
  .timeline-wrap {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 8px 10px;
  }
  .timeline-label {
    display: flex;
    justify-content: space-between;
    font-size: 11px;
    color: var(--muted);
    margin-bottom: 6px;
  }
  .timeline-bar {
    position: relative;
    height: 18px;
    background: #0b0f14;
    border-radius: 4px;
    overflow: hidden;
    cursor: pointer;
    border: 1px solid var(--border);
  }
  .tl-cut {
    position: absolute;
    top: 0;
    bottom: 0;
    background: rgba(88, 166, 255, 0.45);
    border-left: 1px solid var(--accent);
    border-right: 1px solid var(--accent);
  }
  .tl-cut.off { background: rgba(139, 148, 158, 0.2); border-color: #484f58; }
  .tl-cut.current { background: rgba(63, 185, 80, 0.75); border-color: #56d364; }
  .tl-head {
    position: absolute;
    top: 0;
    bottom: 0;
    width: 2px;
    background: #ff7b72;
    pointer-events: none;
  }

  .controls-card {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .ctrl-row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    justify-content: space-between;
  }
  .ctrl-group { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
  .time-readout { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px; color: var(--accent); }
  .current-info h2 { margin: 0 0 4px 0; font-size: 14.5px; }
  .current-info p { margin: 0; font-size: 12.5px; color: var(--muted); line-height: 1.45; }
  .quote-box {
    background: #0b0f14;
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 8px 10px;
    font-size: 12px;
    color: #c9d1d9;
    line-height: 1.45;
  }
  .quote-box strong { color: var(--accent); }

  .list-pane {
    display: flex;
    flex-direction: column;
    min-height: 0;
    background: var(--bg);
  }
  .list-header {
    padding: 10px 14px;
    background: var(--panel);
    border-bottom: 1px solid var(--border);
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 12.5px;
    color: var(--muted);
  }
  .cut-list {
    overflow-y: auto;
    padding: 10px 12px;
    display: flex;
    flex-direction: column;
    gap: 8px;
    flex: 1;
  }
  .cut-card {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px 12px;
    cursor: pointer;
    transition: border-color 0.15s, background 0.15s;
  }
  .cut-card:hover { border-color: #4b5563; background: #1a212b; }
  .cut-card.active { border-color: var(--accent); background: #162233; }
  .cut-card.unselected { opacity: 0.52; }
  .cut-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 4px;
  }
  .cut-left { display: flex; align-items: center; gap: 8px; min-width: 0; }
  .cut-id {
    font-family: ui-monospace, monospace;
    font-size: 11.5px;
    font-weight: 700;
    padding: 2px 6px;
    border-radius: 4px;
    background: rgba(88, 166, 255, 0.16);
    color: var(--accent);
    flex-shrink: 0;
  }
  .cut-title { font-size: 13px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .cut-meta {
    font-family: ui-monospace, monospace;
    font-size: 11.5px;
    color: var(--muted);
    white-space: nowrap;
  }
  .cut-summary { font-size: 12px; color: #b1bac4; line-height: 1.4; margin-top: 4px; }
  .cut-toggle { width: 16px; height: 16px; accent-color: var(--green); cursor: pointer; flex-shrink: 0; }

  .tabs { display: flex; gap: 6px; }
  .tabs button.on { background: #1f6feb; border-color: #388bfd; font-weight: 600; }
  .sub-tools { padding: 10px 12px; border-bottom: 1px solid var(--border); display: flex; flex-direction: column; gap: 8px; background: var(--panel); }
  .sub-tools .row { display: flex; align-items: center; gap: 6px; font-size: 12.5px; color: var(--muted); }
  .sub-tools input[type=text], .seg textarea, .seg select, #sourcePick {
    background: #0b0f14; color: var(--text); border: 1px solid var(--border); border-radius: 6px; padding: 6px 8px; font: inherit; font-size: 13px; min-width: 0;
  }
  .sub-tools input[type=text] { flex: 1; }
  .seg { display: grid; grid-template-columns: 62px 92px minmax(0, 1fr); gap: 8px; align-items: start; padding: 6px 8px; border: 1px solid transparent; border-left: 3px solid var(--role, #fff); border-radius: 6px; background: var(--panel); }
  .seg.now { border-color: var(--accent); background: #162233; }
  .seg.edited textarea { border-color: var(--amber); }
  .seg button { font-family: ui-monospace, monospace; padding: 6px 4px; }
  .seg select { padding: 5px 4px; font-size: 12px; }
  .seg textarea { resize: none; overflow: hidden; line-height: 1.45; font-size: 14px; width: 100%; display: block; }
  .seg textarea:focus, .sub-tools input:focus { outline: 1px solid var(--accent); }
  [hidden] { display: none !important; }

  .toast {
    position: fixed;
    bottom: 18px;
    right: 18px;
    background: #238636;
    color: #fff;
    padding: 9px 14px;
    border-radius: 7px;
    font-size: 13px;
    font-weight: 600;
    box-shadow: 0 6px 20px rgba(0, 0, 0, 0.45);
    opacity: 0;
    transform: translateY(8px);
    transition: opacity 0.2s, transform 0.2s;
    pointer-events: none;
  }
  .toast.show { opacity: 1; transform: translateY(0); }
  .shortcuts { font-size: 11px; color: var(--muted); }
  kbd {
    background: var(--panel2);
    border: 1px solid var(--border);
    border-radius: 3px;
    padding: 1px 4px;
    font-family: ui-monospace, monospace;
    font-size: 10.5px;
  }
</style>
</head>
<body>
<header>
  <div class="title-wrap">
    <h1 id="projectTitle">Cut Reviewer</h1>
    <span class="stats-pill" id="statsPill">로딩 중...</span>
  </div>
  <div class="actions">
    <select id="sourcePick" title="원본 영상" hidden></select>
    <button id="btnSequence" class="accent" title="선택된 컷만 이어서 가편집 시사회 재생">▶ 선택 컷 연속 재생</button>
    <button id="btnExportXml" title="DaVinci Resolve / Premiere용 FCPXML 다운로드">FCPXML 내보내기</button>
    <button id="btnSave" class="primary" title="현재 선택·구간을 cuts.json에 저장 (단축키 S)">cuts.json 저장</button>
  </div>
</header>

<main>
  <section class="player-pane">
    <div class="video-box">
      <video id="video" controls preload="metadata" src="/video"></video>
      <div class="mode-badge" id="modeBadge">대기 중</div>
      <div class="sub-overlay" id="subOverlay" style="display:none;"><span id="subText"></span></div>
    </div>

    <div class="timeline-wrap">
      <div class="timeline-label">
        <span>전체 원본 타임라인 (<span id="origDurLabel">00:00</span>)</span>
        <span class="time-readout" id="playheadReadout">00:00.00</span>
      </div>
      <div class="timeline-bar" id="timelineBar">
        <div class="tl-head" id="tlHead" style="left:0%"></div>
      </div>
    </div>

    <div class="controls-card">
      <div class="current-info">
        <h2 id="curTitle">컷을 클릭하면 해당 시점으로 즉시 이동합니다</h2>
        <p id="curSummary"></p>
      </div>

      <div class="ctrl-row">
        <div class="ctrl-group">
          <button class="sm" id="btnReplayCut">↻ 현재 컷 다시재생</button>
          <button class="sm" id="btnPreContext">⏪ 앞 -5초 맥락</button>
          <button class="sm" id="btnPostContext">⏩ 끝 +5초 맥락</button>
          <button class="sm" id="btnToggleSub">자막 ON</button>
        </div>
        <div class="ctrl-group">
          <span class="time-readout" id="curRangeLabel">-</span>
        </div>
      </div>

      <div class="ctrl-row">
        <div class="ctrl-group">
          <span style="font-size:11.5px;color:var(--muted);">시작점:</span>
          <button class="sm" id="btnStartMinus">-0.5s</button>
          <button class="sm" id="btnStartPlus">+0.5s</button>
          <button class="sm" id="btnSetStartHere">현재시점</button>
        </div>
        <div class="ctrl-group">
          <span style="font-size:11.5px;color:var(--muted);">종료점:</span>
          <button class="sm" id="btnEndMinus">-0.5s</button>
          <button class="sm" id="btnEndPlus">+0.5s</button>
          <button class="sm" id="btnSetEndHere">현재시점</button>
        </div>
      </div>

      <div class="quote-box" id="quoteBox">
        <div><strong>시작:</strong> <span id="qStart">-</span></div>
        <div><strong>종료:</strong> <span id="qEnd">-</span></div>
      </div>

      <div class="shortcuts">
        단축키: <kbd>Space</kbd> 재생/정지 · <kbd>J</kbd>/<kbd>K</kbd> 이전/다음 컷 · <kbd>X</kbd> 선택 토글 · <kbd>S</kbd> 저장
      </div>
    </div>
  </section>

  <aside class="list-pane">
    <div class="list-header">
      <div class="tabs">
        <button class="sm on" id="tabCuts">컷</button>
        <button class="sm" id="tabSubs">자막 교정</button>
      </div>
      <span id="dirtyFlag" style="color:var(--amber);display:none;">● 미저장 변경</span>
    </div>
    <div class="cut-list" id="cutList"></div>
    <div class="sub-tools" id="subTools" hidden>
      <div class="row">
        <input type="text" id="subFind" placeholder="틀린 표기 또는 찾을 말" />
        <span>→</span>
        <input type="text" id="subTo" placeholder="바른 표기" />
        <button class="sm" id="btnReplaceAll" disabled>모두 바꾸기</button>
      </div>
      <div class="row">
        <label><input type="checkbox" id="onlySelected" checked /> 고른 컷만</label>
        <span id="subCount" style="flex:1"></span>
        <button class="sm primary" id="btnSaveSubs" disabled>자막 저장</button>
        <button class="sm" id="btnBuild" hidden title="고친 내용으로 자막 파일을 다시 만들고 규격을 검사">자막 적용·검사</button>
        <button class="sm" id="btnRender" hidden title="고친 자막으로 완성 영상을 다시 만든다">영상 만들기</button>
      </div>
      <div class="row" id="jobLine" hidden></div>
    </div>
    <div class="cut-list" id="subList" hidden></div>
  </aside>
</main>

<div class="toast" id="toast"></div>

<script>
const video = document.getElementById('video');
const cutListEl = document.getElementById('cutList');
const statsPill = document.getElementById('statsPill');
const modeBadge = document.getElementById('modeBadge');
const subOverlay = document.getElementById('subOverlay');
const subText = document.getElementById('subText');
const timelineBar = document.getElementById('timelineBar');
const tlHead = document.getElementById('tlHead');
const playheadReadout = document.getElementById('playheadReadout');
const origDurLabel = document.getElementById('origDurLabel');
const dirtyFlag = document.getElementById('dirtyFlag');

let state = {
  cutsData: null,
  segments: [],
  activeIdx: 0,
  mode: 'single', // 'single' | 'sequence' | 'free'
  stopAt: null,
  showSubs: true,
  dirty: false,
  source: '',
  roles: [],
};

function fmt(sec) {
  sec = Math.max(0, Number(sec) || 0);
  const m = Math.floor(sec / 60);
  const s = (sec % 60).toFixed(2).padStart(5, '0');
  return `${String(m).padStart(2, '0')}:${s}`;
}

function fmtShort(sec) {
  sec = Math.max(0, Math.round(Number(sec) || 0));
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

function toast(msg, isErr = false) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.style.background = isErr ? '#da3633' : '#238636';
  el.classList.add('show');
  setTimeout(() => el.classList.remove('show'), 2200);
}

function setDirty(v) {
  state.dirty = v;
  dirtyFlag.style.display = v ? 'inline' : 'none';
}

function recomputeStats() {
  const d = state.cutsData;
  let selDur = 0, selCount = 0, selSegs = 0;
  for (const c of d.cuts) {
    c.duration = Number(Math.max(0.2, c.end - c.start).toFixed(2));
    if (c.selected) {
      selDur += c.duration;
      selCount += 1;
      selSegs += (c.segment_count || 0);
    }
  }
  const origDur = d.original_duration_sec || video.duration || 1;
  const pct = ((1 - selDur / origDur) * 100).toFixed(1);
  statsPill.textContent = `선택 ${selCount}컷 · ${fmtShort(selDur)} (${pct}% 압축 · ${selSegs}세그먼트)`;
  origDurLabel.textContent = fmtShort(origDur);
}

function renderTimeline() {
  timelineBar.querySelectorAll('.tl-cut').forEach(el => el.remove());
  const d = state.cutsData;
  const total = d.original_duration_sec || 3672;
  d.cuts.forEach((c, idx) => {
    const div = document.createElement('div');
    div.className = 'tl-cut' + (c.selected ? '' : ' off') + (idx === state.activeIdx ? ' current' : '');
    div.style.left = `${(c.start / total) * 100}%`;
    div.style.width = `${Math.max(0.35, ((c.end - c.start) / total) * 100)}%`;
    div.title = `${c.cut_id}: ${c.title} (${fmt(c.start)}~${fmt(c.end)})`;
    div.onclick = (e) => { e.stopPropagation(); playCut(idx); };
    timelineBar.insertBefore(div, tlHead);
  });
}

function renderList() {
  cutListEl.innerHTML = '';
  state.cutsData.cuts.forEach((c, idx) => {
    const card = document.createElement('div');
    card.className = 'cut-card' + (idx === state.activeIdx ? ' active' : '') + (c.selected ? '' : ' unselected');
    card.innerHTML = `
      <div class="cut-top">
        <div class="cut-left">
          <input type="checkbox" class="cut-toggle" ${c.selected ? 'checked' : ''} />
          <span class="cut-id">${c.cut_id}</span>
          <span class="cut-title" title="${c.title}">${c.title}</span>
        </div>
        <span class="cut-meta">${fmtShort(c.start)}~${fmtShort(c.end)} (${c.duration.toFixed(1)}s)</span>
      </div>
      <div class="cut-summary">${c.ko_summary || ''}</div>
    `;
    const cb = card.querySelector('.cut-toggle');
    cb.addEventListener('click', (e) => {
      e.stopPropagation();
      c.selected = cb.checked;
      setDirty(true);
      recomputeStats();
      renderList();
      renderTimeline();
    });
    card.addEventListener('click', () => playCut(idx));
    cutListEl.appendChild(card);
  });
}

function renderActivePanel() {
  const c = state.cutsData.cuts[state.activeIdx];
  if (!c) return;
  document.getElementById('curTitle').textContent = `[${c.cut_id}] ${c.title}`;
  document.getElementById('curSummary').textContent = `${c.ko_summary || ''} — ${c.editorial_reason || ''}`;
  document.getElementById('curRangeLabel').textContent = `${fmt(c.start)} → ${fmt(c.end)} (${c.duration.toFixed(1)}초)`;
  document.getElementById('qStart').textContent = c.preview_start || '-';
  document.getElementById('qEnd').textContent = c.preview_end || '-';
}

function playCut(idx, { startOverride = null, endOverride = null, mode = 'single' } = {}) {
  state.activeIdx = idx;
  state.mode = mode;
  const c = state.cutsData.cuts[idx];
  const s = startOverride !== null ? Math.max(0, startOverride) : c.start;
  const e = endOverride !== null ? endOverride : c.end;
  state.stopAt = e;

  document.getElementById('btnSequence').classList.toggle('active', mode === 'sequence');
  modeBadge.textContent = mode === 'sequence'
    ? `연속 시사회 · ${c.cut_id} (${fmtShort(c.start)}~${fmtShort(c.end)})`
    : `${c.cut_id} 재생 (${fmtShort(s)}~${fmtShort(e)})`;

  renderActivePanel();
  renderList();
  renderTimeline();

  video.currentTime = s;
  video.play().catch(() => {});
}

function playSequenceFrom(startCutIdx = null) {
  const selectedIndices = state.cutsData.cuts
    .map((c, i) => (c.selected ? i : -1))
    .filter(i => i >= 0);
  if (!selectedIndices.length) {
    toast('선택된 컷이 없습니다', true);
    return;
  }
  const first = startCutIdx !== null ? startCutIdx : selectedIndices[0];
  playCut(first, { mode: 'sequence' });
}

video.addEventListener('timeupdate', () => {
  const t = video.currentTime;
  const total = state.cutsData?.original_duration_sec || video.duration || 1;
  playheadReadout.textContent = fmt(t);
  tlHead.style.left = `${Math.min(100, (t / total) * 100)}%`;

  // Synced subtitle overlay
  if (state.showSubs && state.segments.length) {
    // Binary search segment containing t
    let lo = 0, hi = state.segments.length - 1, found = null;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      const seg = state.segments[mid];
      if (t < seg.start) hi = mid - 1;
      else if (t > seg.end) lo = mid + 1;
      else { found = seg; break; }
    }
    if (found) {
      subText.textContent = found.text;
      subOverlay.style.display = 'block';
    } else {
      subOverlay.style.display = 'none';
    }
  } else {
    subOverlay.style.display = 'none';
  }

  // Handle cut end boundary
  if (state.stopAt !== null && t >= state.stopAt) {
    if (state.mode === 'sequence') {
      const nextIdx = state.cutsData.cuts.findIndex((c, i) => i > state.activeIdx && c.selected);
      if (nextIdx >= 0) {
        playCut(nextIdx, { mode: 'sequence' });
      } else {
        video.pause();
        state.mode = 'single';
        state.stopAt = null;
        document.getElementById('btnSequence').classList.remove('active');
        modeBadge.textContent = '연속 시사회 완료';
        toast('선택 컷 연속 시사회가 완료됐습니다');
      }
    } else if (state.mode === 'single') {
      video.pause();
      state.stopAt = null;
    }
  }
});

timelineBar.addEventListener('click', (e) => {
  const rect = timelineBar.getBoundingClientRect();
  const ratio = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
  const total = state.cutsData.original_duration_sec || video.duration || 1;
  state.mode = 'free';
  state.stopAt = null;
  document.getElementById('btnSequence').classList.remove('active');
  modeBadge.textContent = '자유 탐색';
  video.currentTime = ratio * total;
  video.play().catch(() => {});
});

// Controls
document.getElementById('btnSequence').onclick = () => {
  if (state.mode === 'sequence') {
    video.pause();
    state.mode = 'single';
    document.getElementById('btnSequence').classList.remove('active');
    modeBadge.textContent = '일시정지';
  } else {
    playSequenceFrom();
  }
};

document.getElementById('btnReplayCut').onclick = () => playCut(state.activeIdx);
document.getElementById('btnPreContext').onclick = () => {
  const c = state.cutsData.cuts[state.activeIdx];
  playCut(state.activeIdx, { startOverride: Math.max(0, c.start - 5), endOverride: c.start + 5 });
};
document.getElementById('btnPostContext').onclick = () => {
  const c = state.cutsData.cuts[state.activeIdx];
  playCut(state.activeIdx, { startOverride: Math.max(0, c.end - 3), endOverride: c.end + 5 });
};

document.getElementById('btnToggleSub').onclick = (e) => {
  state.showSubs = !state.showSubs;
  e.target.textContent = state.showSubs ? '자막 ON' : '자막 OFF';
};

function nudge(field, delta) {
  const c = state.cutsData.cuts[state.activeIdx];
  c[field] = Number(Math.max(0, c[field] + delta).toFixed(2));
  if (c.end <= c.start + 0.5) c.end = Number((c.start + 0.5).toFixed(2));
  setDirty(true);
  recomputeStats();
  renderActivePanel();
  renderList();
  renderTimeline();
}

document.getElementById('btnStartMinus').onclick = () => { nudge('start', -0.5); playCut(state.activeIdx); };
document.getElementById('btnStartPlus').onclick = () => { nudge('start', 0.5); playCut(state.activeIdx); };
document.getElementById('btnEndMinus').onclick = () => { nudge('end', -0.5); playCut(state.activeIdx, { startOverride: Math.max(0, state.cutsData.cuts[state.activeIdx].end - 3) }); };
document.getElementById('btnEndPlus').onclick = () => { nudge('end', 0.5); playCut(state.activeIdx, { startOverride: Math.max(0, state.cutsData.cuts[state.activeIdx].end - 3) }); };
document.getElementById('btnSetStartHere').onclick = () => {
  const c = state.cutsData.cuts[state.activeIdx];
  c.start = Number(video.currentTime.toFixed(2));
  nudge('start', 0);
  toast(`${c.cut_id} 시작점 → ${fmt(c.start)}`);
};
document.getElementById('btnSetEndHere').onclick = () => {
  const c = state.cutsData.cuts[state.activeIdx];
  c.end = Number(video.currentTime.toFixed(2));
  nudge('end', 0);
  toast(`${c.cut_id} 종료점 → ${fmt(c.end)}`);
};

async function saveCuts() {
  recomputeStats();
  const res = await fetch('/api/save' + srcQuery(), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(state.cutsData),
  });
  if (res.ok) {
    setDirty(false);
    toast('cuts.json 저장 완료!');
  } else {
    toast('저장 실패', true);
  }
}
document.getElementById('btnSave').onclick = saveCuts;
document.getElementById('btnExportXml').onclick = () => {
  window.location.href = '/api/export/fcpxml' + srcQuery();
};

document.addEventListener('keydown', (e) => {
  if (['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName)) return;
  if (e.code === 'Space') {
    e.preventDefault();
    if (video.paused) video.play(); else video.pause();
  } else if (e.key === 'j' || e.key === 'J') {
    playCut(Math.max(0, state.activeIdx - 1));
  } else if (e.key === 'k' || e.key === 'K') {
    playCut(Math.min(state.cutsData.cuts.length - 1, state.activeIdx + 1));
  } else if (e.key === 'x' || e.key === 'X') {
    const c = state.cutsData.cuts[state.activeIdx];
    c.selected = !c.selected;
    setDirty(true);
    recomputeStats();
    renderList();
    renderTimeline();
  } else if (e.key === 's' || e.key === 'S') {
    e.preventDefault();
    saveCuts();
  }
});

// ---------- 자막 교정 ----------
const $ = (id) => document.getElementById(id);
const srcQuery = () => (state.source ? `?source=${encodeURIComponent(state.source)}` : '');
let terms = [];      // 저장할 [틀린 표기, 바른 표기]
let nowSeg = null;

async function post(url, body) {
  const res = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || '요청 실패');
  return data;
}

const isEdited = (s) => s.text !== s.savedText || s.speaker_role !== s.savedRole;
const inSelected = (s) => state.cutsData.cuts.some(c => c.selected && s.end > c.start && s.start < c.end);

function refreshSubButtons() {
  const n = state.segments.filter(isEdited).length;
  $('btnSaveSubs').disabled = !n && !terms.length;
  $('btnSaveSubs').textContent = n ? `자막 저장 (${n})` : '자막 저장';
  const from = $('subFind').value.trim();
  const to = $('subTo').value.trim();
  const hits = from ? state.segments.filter(s => s.text.includes(from)).length : 0;
  $('btnReplaceAll').disabled = from.length < 2 || !to || from === to || !hits;
  $('btnReplaceAll').textContent = hits && from.length >= 2 ? `모두 바꾸기 (${hits})` : '모두 바꾸기';
}

function fit(area) { area.style.height = 'auto'; area.style.height = `${area.scrollHeight + 2}px`; }

function renderSubs() {
  const find = $('subFind').value.trim();
  const list = state.segments.filter(s => (!$('onlySelected').checked || inSelected(s)) && (!find || s.text.includes(find) || isEdited(s)));
  $('subCount').textContent = `${list.length}문장`;
  const box = $('subList');
  box.innerHTML = '';
  for (const s of list) {
    const row = document.createElement('div');
    row.className = 'seg' + (isEdited(s) ? ' edited' : '');
    row.dataset.id = s.id;
    const play = document.createElement('button');
    play.textContent = fmtShort(s.start);
    play.title = '이 문장 듣기';
    play.onclick = () => playSegment(s);
    const role = document.createElement('select');
    role.title = '말한 사람';
    for (const r of state.roles) role.add(new Option(r.label, r.id, false, r.id === s.speaker_role));
    const paint = () => row.style.setProperty('--role', (state.roles.find(r => r.id === s.speaker_role) || {}).color || '#8b949e');
    paint();
    role.disabled = state.roles.length < 2;
    const area = document.createElement('textarea');
    area.rows = 1;
    area.value = s.text;
    const changed = () => { row.classList.toggle('edited', isEdited(s)); refreshSubButtons(); };
    role.onchange = () => { s.speaker_role = role.value; paint(); changed(); };
    area.oninput = () => { s.text = area.value.replace(/\s*\n\s*/g, ' '); fit(area); changed(); if (nowSeg === s) subText.textContent = s.text; };
    area.onkeydown = (e) => {
      if (e.isComposing) return;
      if (e.key === 'Enter') { e.preventDefault(); playSegment(s); }
      if (e.key === 'Escape') { area.value = s.text = s.savedText; fit(area); changed(); }
    };
    row.append(play, role, area);
    box.appendChild(row);
    fit(area);
  }
  refreshSubButtons();
}

function playSegment(s) {
  state.mode = 'single';
  state.stopAt = s.end + 0.15;
  $('btnSequence').classList.remove('active');
  modeBadge.textContent = `문장 재생 ${fmtShort(s.start)}`;
  video.currentTime = Math.max(0, s.start - 0.15);
  video.play().catch(() => {});
}

video.addEventListener('timeupdate', () => {
  const t = video.currentTime;
  const seg = state.segments.find(s => t >= s.start && t <= s.end) || null;
  if (seg === nowSeg) return;
  nowSeg = seg;
  document.querySelectorAll('.seg.now').forEach(el => el.classList.remove('now'));
  const row = seg && document.querySelector(`.seg[data-id="${seg.id}"]`);
  if (row) {
    row.classList.add('now');
    if (!$('subList').contains(document.activeElement)) row.scrollIntoView({ block: 'nearest' });
  }
});

function showTab(subs) {
  $('tabSubs').classList.toggle('on', subs);
  $('tabCuts').classList.toggle('on', !subs);
  $('subTools').hidden = $('subList').hidden = !subs;
  cutListEl.hidden = subs;
  if (subs) renderSubs();
}
$('tabCuts').onclick = () => showTab(false);
$('tabSubs').onclick = () => showTab(true);
$('onlySelected').onchange = renderSubs;
$('subFind').oninput = renderSubs;
$('subTo').oninput = refreshSubButtons;

$('btnReplaceAll').onclick = () => {
  const from = $('subFind').value.trim();
  const to = $('subTo').value.trim();
  let n = 0;
  for (const s of state.segments) if (s.text.includes(from)) { s.text = s.text.split(from).join(to); n += 1; }
  terms.push([from, to]);
  $('subFind').value = to;  // 바뀐 문장만 남겨 바로 확인하게 한다
  $('subTo').value = '';
  renderSubs();
  toast(`${from} → ${to}: ${n}문장을 바꿨습니다. 저장하면 확정됩니다`);
};

async function saveSubs() {
  const edits = state.segments.filter(isEdited).map(s => ({
    id: s.id,
    ...(s.text !== s.savedText ? { text: s.text } : {}),
    ...(s.speaker_role !== s.savedRole ? { speaker_role: s.speaker_role } : {}),
  }));
  if (!edits.length && !terms.length) return true;
  try {
    const data = await post('/api/segments' + srcQuery(), { edits, terms });
    terms = [];
    setSegments(data.segments);
    renderSubs();
    toast(`자막 ${edits.length}문장을 저장했습니다`);
    return true;
  } catch (err) { toast(err.message, true); return false; }
}
$('btnSaveSubs').onclick = saveSubs;

async function runJob(name, label) {
  if (!(await saveSubs())) return;
  if (state.dirty) await saveCuts();
  const line = $('jobLine');
  line.hidden = false;
  $('btnBuild').disabled = $('btnRender').disabled = true;
  const t0 = Date.now();
  try {
    await post(`/api/${name}`);
    let job;
    do {
      line.textContent = `${label} 중 · ${Math.round((Date.now() - t0) / 1000)}초`;
      await new Promise(r => setTimeout(r, 500));
      job = await (await fetch('/api/job')).json();
    } while (job.state === 'running');
    if (job.state === 'failed') throw new Error(job.error);
    const r = job.result;
    line.style.color = r.ok ? 'var(--green)' : 'var(--red)';
    line.textContent = r.files ? `완성: ${r.files.join(', ')}`
      : r.outputs.map(o => `${o.output}: 자막 ${o.cues}개, ${o.problems.length ? o.problems.join(' / ') : '규격 위반 0건'}`).join('  ·  ');
  } catch (err) { line.style.color = 'var(--red)'; line.textContent = err.message; }
  $('btnBuild').disabled = $('btnRender').disabled = false;
}
$('btnBuild').onclick = () => runJob('build', '자막 적용');
$('btnRender').onclick = () => runJob('render', '영상 만들기');

function setSegments(list) {
  state.segments = (list || []).map(s => ({ ...s, savedText: s.text, savedRole: s.speaker_role }));
}

window.addEventListener('beforeunload', (e) => {
  if (state.dirty || terms.length || state.segments.some(isEdited)) e.preventDefault();
});

$('sourcePick').onchange = async (e) => {
  const next = e.target.value;
  if (!(await saveSubs())) { e.target.value = state.source; return; }
  if (state.dirty) await saveCuts();
  state.activeIdx = 0;
  state.stopAt = null;
  nowSeg = null;
  await init(next);
  video.src = '/video' + srcQuery();
  if (!$('subList').hidden) renderSubs();
};

async function init(source = '') {
  const res = await fetch('/api/data' + (source ? `?source=${encodeURIComponent(source)}` : ''));
  const data = await res.json();
  state.cutsData = data.cuts;
  state.source = data.source || '';
  state.roles = data.roles || [];
  setSegments(data.segments);
  const pick = $('sourcePick');
  pick.innerHTML = '';
  for (const s of data.sources || []) pick.add(new Option(s.label, s.id, false, s.id === data.source));
  pick.hidden = pick.options.length < 2;
  $('btnBuild').hidden = $('btnRender').hidden = !data.can_build;
  $('projectTitle').textContent = `검수 화면 · ${data.project_name}`;
  recomputeStats();
  renderActivePanel();
  renderList();
  renderTimeline();
}
init();
</script>
</body>
</html>
"""


def build_fcpxml(name: str, video_path: Path, cuts_data: dict[str, Any], fps: int = 24) -> str:
    video_path = video_path.resolve()
    orig_dur = float(cuts_data.get("original_duration_sec", 3672))
    selected = [c for c in cuts_data.get("cuts", []) if c.get("selected")]

    def to_fcp_time(sec: float) -> str:
        frames = int(round(sec * fps))
        return f"{frames * 100}/{fps * 100}s"

    clips_xml = []
    offset_sec = 0.0
    for c in selected:
        dur = max(0.2, float(c["end"]) - float(c["start"]))
        name = html.escape(f"{c['cut_id']} {c['title']}")
        clips_xml.append(
            f'            <asset-clip ref="r2" name="{name}" '
            f'offset="{to_fcp_time(offset_sec)}" '
            f'start="{to_fcp_time(float(c["start"]))}" '
            f'duration="{to_fcp_time(dur)}" tcFormat="NDF"/>'
        )
        offset_sec += dur

    src_url = html.escape(video_path.as_uri())
    proj_name = html.escape(name)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.10">
  <resources>
    <format id="r1" name="FFVideoFormat1080p{fps}" frameDuration="100/{fps * 100}s" width="1920" height="1080"/>
    <asset id="r2" name="{html.escape(video_path.name)}" start="0s" duration="{to_fcp_time(orig_dur)}" hasVideo="1" hasAudio="1" format="r1">
      <media-rep kind="original-media" src="{src_url}"/>
    </asset>
  </resources>
  <library>
    <event name="{proj_name}">
      <project name="{proj_name}_RoughCut">
        <sequence format="r1" duration="{to_fcp_time(offset_sec)}" tcStart="0s" tcFormat="NDF">
          <spine>
{chr(10).join(clips_xml)}
          </spine>
        </sequence>
      </project>
    </event>
  </library>
</fcpxml>
"""


def write_json_atomic(path: Path, data: Any) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_bytes((json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    os.replace(tmp, path)


class FolderBackend:
    """Plain project folder: 01_source/original.mp4, 03_edit/cuts.json, 02_subtitle/transcript.json."""

    def __init__(self, project_dir: Path):
        self.root = project_dir
        self.name = project_dir.name
        self.cuts_path = project_dir / "03_edit/cuts.json"
        self.transcript_path = project_dir / "02_subtitle/transcript.json"

    def _transcript(self) -> dict[str, Any]:
        if not self.transcript_path.exists():
            return {"segments": []}
        return json.loads(self.transcript_path.read_text(encoding="utf-8"))

    def load(self, sid: str | None = None) -> dict[str, Any]:
        segs = [
            {"id": s["id"], "start": s["start"], "end": s["end"], "text": s["text"],
             "speaker_role": str(s.get("speaker_role") or s.get("speaker") or "")}
            for s in self._transcript().get("segments", [])
        ]
        colors = ["#FFFFFF", "#7DD3FC", "#FDE68A", "#86EFAC", "#F9A8D4"]
        names = sorted({s["speaker_role"] for s in segs if s["speaker_role"]})
        return {
            "cuts": json.loads(self.cuts_path.read_text(encoding="utf-8")),
            "segments": segs,
            "roles": [{"id": n, "label": n, "color": colors[i % len(colors)]} for i, n in enumerate(names)],
        }

    def video(self, sid: str | None = None) -> Path:
        return self.root / "01_source/original.mp4"

    def save_cuts(self, data: dict[str, Any], sid: str | None = None) -> None:
        orig_dur = float(data.get("original_duration_sec", 1)) or 1.0
        orig_segs = int(data.get("original_segment_count", 1)) or 1
        sel_dur = 0.0
        sel_segs = 0
        for c in data.get("cuts", []):
            c["duration"] = round(max(0.2, float(c["end"]) - float(c["start"])), 2)
            if c.get("selected"):
                sel_dur += c["duration"]
                sel_segs += int(c.get("segment_count", 0))
        data["selected_duration_sec"] = round(sel_dur, 2)
        data["selected_segment_count"] = sel_segs
        data["compression_ratio_pct"] = round((1 - sel_dur / orig_dur) * 100, 1)
        data["segment_reduction_pct"] = round((1 - sel_segs / orig_segs) * 100, 1)
        write_json_atomic(self.cuts_path, data)

    def save_segments(self, edits: list[dict[str, Any]], terms: list[list[str]], sid: str | None = None) -> None:
        # Terms are already applied to the edited sentences by the page; there is no glossary file here.
        data = self._transcript()
        by_id = {s["id"]: s for s in data["segments"]}
        for e in edits:
            seg = by_id[e["id"]]
            if "text" in e:
                seg.setdefault("text_raw", seg["text"])
                seg["text"] = str(e["text"])
            if e.get("speaker_role"):
                seg["speaker_role"] = str(e["speaker_role"])
        write_json_atomic(self.transcript_path, data)


def make_handler(backend: Any):
    """backend: name, load(sid), video(sid), save_cuts(data, sid), save_segments(edits, terms, sid); build()/render() optional."""
    write_lock = threading.Lock()
    job: dict[str, Any] = {"state": "none"}

    def start_job(work: Any) -> bool:
        with write_lock:
            if job["state"] == "running":
                return False
            job.clear()
            job["state"] = "running"

        def run() -> None:
            try:
                job.update(result=work(), state="done")
            except Exception as e:  # shown on the page
                job.update(error=str(e), state="failed")

        threading.Thread(target=run, daemon=True).start()
        return True

    class ReviewerHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            # Keep daemon stdout clean
            return

        def _send_json(self, obj: Any, status: int = 200) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _serve_video_range(self, video_path: Path) -> None:
            if not video_path.exists():
                self.send_error(HTTPStatus.NOT_FOUND, "Video not found")
                return
            file_size = video_path.stat().st_size
            ctype = mimetypes.guess_type(str(video_path))[0] or "video/mp4"
            range_header = self.headers.get("Range")

            start = 0
            end = file_size - 1
            status = HTTPStatus.OK

            if range_header:
                m = re.match(r"bytes=(\d*)-(\d*)", range_header.strip())
                if m:
                    if m.group(1):
                        start = int(m.group(1))
                    if m.group(2):
                        end = int(m.group(2))
                    if start >= file_size:
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Content-Range", f"bytes */{file_size}")
                        self.end_headers()
                        return
                    end = min(end, file_size - 1)
                    status = HTTPStatus.PARTIAL_CONTENT

            length = end - start + 1
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if status == HTTPStatus.PARTIAL_CONTENT:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.end_headers()

            try:
                with video_path.open("rb") as f:
                    f.seek(start)
                    remaining = length
                    chunk_size = 256 * 1024
                    while remaining > 0:
                        buf = f.read(min(chunk_size, remaining))
                        if not buf:
                            break
                        self.wfile.write(buf)
                        remaining -= len(buf)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _send_bytes(self, raw: bytes, ctype: str, *headers: tuple[str, str]) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            for key, value in headers:
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            url = urlparse(self.path)
            sid = parse_qs(url.query).get("source", [None])[0]
            try:
                if url.path == "/":
                    self._send_bytes(HTML_PAGE.encode("utf-8"), "text/html; charset=utf-8")
                elif url.path == "/video":
                    self._serve_video_range(backend.video(sid))
                elif url.path == "/api/data":
                    self._send_json({"project_name": backend.name, **backend.load(sid)})
                elif url.path == "/api/job":
                    self._send_json(dict(job))
                elif url.path == "/api/export/fcpxml":
                    xml = build_fcpxml(backend.name, backend.video(sid), backend.load(sid)["cuts"])
                    self._send_bytes(
                        xml.encode("utf-8"), "application/xml; charset=utf-8",
                        ("Content-Disposition", f"attachment; filename*=UTF-8''{quote(backend.name)}_roughcut.fcpxml"),
                    )
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:
                self._send_json({"error": str(e)}, 400)

        def do_POST(self) -> None:
            url = urlparse(self.path)
            sid = parse_qs(url.query).get("source", [None])[0]
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).netloc != self.headers.get("Host"):  # other sites must not write here
                self._send_json({"error": "허용되지 않은 요청입니다."}, 403)
                return
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
                if url.path == "/api/save":
                    with write_lock:
                        backend.save_cuts(body, sid)
                    self._send_json({"ok": True})
                elif url.path == "/api/segments":
                    with write_lock:
                        backend.save_segments(body.get("edits", []), body.get("terms", []), sid)
                    self._send_json({"ok": True, "segments": backend.load(sid)["segments"]})
                elif url.path in ("/api/build", "/api/render") and hasattr(backend, url.path[5:]):
                    if not start_job(getattr(backend, url.path[5:])):
                        raise ValueError("다른 작업이 아직 실행 중입니다.")
                    self._send_json({"ok": True})
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)
            except Exception as e:
                self._send_json({"error": str(e)}, 400)

    return ReviewerHandler


def make_server(backend: Any, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(backend))


def main() -> None:
    parser = argparse.ArgumentParser(description="Local HTTP Range Cut Reviewer")
    parser.add_argument("--project", required=True, type=Path, help="Project directory (e.g. 02_YC_Alexandr_Wang)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()

    proj = args.project.resolve()
    backend = FolderBackend(proj)
    if not backend.cuts_path.exists():
        raise SystemExit(f"cuts.json not found: {backend.cuts_path}")
    if not backend.video().exists():
        raise SystemExit(f"original.mp4 not found: {backend.video()}")

    server = make_server(backend, args.host, args.port)
    print(f"Cut Reviewer running at http://{args.host}:{args.port} (project={proj.name})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
