from __future__ import annotations

import base64
import hmac
import html
import json
import logging
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape as xml_escape

import qrcode
from aiohttp import web

from apple_accounts import group_items_by_apple_account
from code_flow import notify_admins_code_request, public_code_state
from config import Content, Settings
from db import Database
from services import activate_order
from utils import format_dt, is_http_url, money, parse_iso, utcnow
from yandex_disk import YandexDiskClient, YandexDiskError

log = logging.getLogger(__name__)

_ICON_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)

BASE_CSS = """
:root {
  --bg:#03060d;
  --bg-soft:#071021;
  --card:#0a1528;
  --card-2:#0d1c36;
  --line:#1a2d4d;
  --line-soft:rgba(92,137,214,.22);
  --text:#f1f5ff;
  --muted:#8aa0c4;
  --accent:#3b82f6;
  --accent-2:#60a5fa;
  --accent-deep:#1d4ed8;
  --ok:#22c55e;
  --warn:#fbbf24;
}
* { box-sizing:border-box; }
html { -webkit-text-size-adjust:100%; }
body {
  margin:0;
  padding:0;
  color:var(--text);
  background:
    radial-gradient(1100px 560px at 86% -12%, rgba(37,99,235,.34), transparent 62%),
    radial-gradient(820px 480px at 4% -2%, rgba(29,78,216,.22), transparent 58%),
    var(--bg);
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif;
  line-height:1.5;
  min-height:100vh;
  min-height:100dvh;
  overflow-x:clip;
}
a { color:var(--accent-2); }
a:focus-visible, button:focus-visible { outline:2px solid #93c5fd; outline-offset:2px; }
/* Telegram iOS in-app browser paints scrolled content above the webview under its top bar.
   A sticky strip painted above the header covers that strip; in normal browsers it stays off-screen. */
.browser-top-cover {
  position:sticky; top:-240px; z-index:101;
  height:240px; margin-top:-240px;
  background:#040914; pointer-events:none;
}
.topbar {
  position:sticky; top:0; z-index:100;
  background:#040914;
  border-bottom:1px solid rgba(96,165,250,.28);
  box-shadow:0 8px 26px rgba(0,0,0,.38);
  isolation:isolate;
}
.topbar-inner {
  max-width:1120px; min-height:60px; margin:0 auto; padding:8px 20px;
  display:flex; align-items:center; justify-content:space-between; gap:14px;
}
.brand { display:flex; align-items:center; gap:10px; flex:0 0 auto; color:var(--text); text-decoration:none; font-weight:800; font-size:20px; letter-spacing:-.02em; }
.brand-mark {
  width:36px; height:36px; border-radius:11px; flex:0 0 auto;
  background:linear-gradient(145deg,#60a5fa,#1d4ed8);
  display:flex; align-items:center; justify-content:center;
  color:#fff; font-weight:900; font-size:13px;
  box-shadow:0 0 24px rgba(59,130,246,.45);
}
.nav { display:flex; align-items:center; gap:16px; font-size:14px; font-weight:600; color:#dbeafe; }
.nav a {
  display:inline-flex; align-items:center; min-height:44px; padding:0 2px;
  color:#dbeafe; text-decoration:none; font-size:14.5px; font-weight:600;
  border-radius:999px; -webkit-tap-highlight-color:transparent;
  transition:color .15s ease, background .15s ease;
}
.nav a:hover { color:#fff; }
.nav .nav-primary {
  color:#fff; font-size:16px; font-weight:800; letter-spacing:-.01em;
  padding:8px 13px; background:rgba(59,130,246,.20);
  border:1px solid rgba(96,165,250,.38);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.05);
}
.nav .nav-primary:hover { background:rgba(59,130,246,.32); color:#fff; }
.nav .pill-link {
  background:var(--card-2); border:1px solid var(--line);
  border-radius:999px; padding:9px 16px; color:var(--text); font-weight:600;
}
.container { max-width:1120px; margin:0 auto; padding:0 20px 56px; }
.container.narrow { max-width:760px; }
#catalog { scroll-margin-top:76px; }
.page-hero {
  display:flex; align-items:center; justify-content:space-between; gap:20px;
  padding:34px 0 22px;
}
.page-hero h1 { font-size:36px; line-height:1.14; margin:0; letter-spacing:-.03em; text-wrap:balance; }
.hero-art {
  width:96px; height:96px; border-radius:24px; flex:0 0 auto;
  background:linear-gradient(145deg,rgba(59,130,246,.38),rgba(10,22,44,.82));
  border:1px solid rgba(96,165,250,.36);
  display:flex; align-items:center; justify-content:center;
  font-size:44px; font-weight:800; color:#bfdbfe;
  box-shadow:0 22px 60px rgba(37,99,235,.32);
}
.card {
  background:linear-gradient(180deg,rgba(13,28,54,.94),rgba(8,17,34,.97));
  border:1px solid var(--line);
  border-radius:22px;
  padding:24px;
  margin:0 0 16px;
  box-shadow:0 16px 44px rgba(0,0,0,.28);
}
.card.flat { background:rgba(9,19,38,.82); }
.success-card { text-align:center; }
.success-icon {
  width:62px; height:62px; border-radius:18px; margin:0 auto 16px;
  background:rgba(34,197,94,.12); color:var(--ok);
  border:1px solid rgba(34,197,94,.34);
  display:flex; align-items:center; justify-content:center;
  font-size:34px; font-weight:800;
}
.success-card h2 { font-size:27px; margin:0 0 12px; letter-spacing:-.02em; }
.order-pill {
  display:inline-flex; padding:6px 16px; border-radius:999px;
  background:rgba(59,130,246,.15); border:1px solid rgba(96,165,250,.38);
  color:#bfdbfe; font-weight:700; margin:0 0 14px; font-size:14px;
}
.success-card p { color:var(--muted); margin:8px auto 0; max-width:640px; font-size:14px; }
.warn-card {
  display:flex; gap:14px; align-items:flex-start;
  background:linear-gradient(180deg,rgba(120,74,15,.25),rgba(39,25,7,.38));
  border:1px solid rgba(251,191,36,.42);
  border-radius:18px; padding:18px 20px; margin:0 0 16px;
}
.warn-icon { font-size:24px; line-height:1; flex:0 0 auto; color:var(--warn); }
.warn-card h3 { margin:0 0 4px; color:#fde68a; font-size:17px; }
.warn-card p { margin:0; color:#e7d7b0; font-size:14px; }
.section-title {
  font-size:12px; letter-spacing:.12em; text-transform:uppercase;
  color:var(--muted); font-weight:700; margin:0 0 14px;
}
.app-row {
  display:flex; align-items:center; gap:14px; padding:14px 16px;
  border:1px solid var(--line); border-radius:18px;
  background:rgba(5,12,25,.72); flex-wrap:wrap;
}
.app-row.app-link {
  text-decoration:none; color:inherit; flex-wrap:nowrap; gap:12px;
  padding:12px 14px; touch-action:manipulation;
  transition:border-color .15s ease, background .15s ease, transform .15s ease;
}
.app-row.app-link:hover {
  border-color:#3b82f6; background:rgba(12,27,52,.9); transform:translateY(-1px);
}
.app-row.app-link:active {
  transform:translateY(0); background:rgba(17,36,68,.95);
}
.app-row.app-link .app-icon { width:52px; height:52px; border-radius:14px; }
.app-row.app-link .app-meta { flex:1 1 0; min-width:0; }
.app-row.app-link .sub { overflow-wrap:anywhere; }
.app-row.app-link .app-open { margin-left:0; align-self:center; }
.app-icon {
  width:56px; height:56px; border-radius:15px; flex:0 0 auto;
  background:linear-gradient(145deg,#1d4ed8,#60a5fa);
  display:flex; align-items:center; justify-content:center;
  font-size:22px; font-weight:800; color:#fff;
  box-shadow:0 10px 24px rgba(37,99,235,.3);
}
.app-icon-img {
  display:block; object-fit:cover; background:#fff;
  border:1px solid var(--line-soft); padding:0;
}
.app-open { margin-left:auto; color:#8fb0dd; font-size:26px; line-height:1; flex:0 0 auto; }
.back-link {
  display:inline-flex; align-items:center; gap:6px; min-height:44px;
  color:#bfdbfe; font-size:14px; font-weight:600; text-decoration:none;
}
.back-link:hover { color:#fff; }
.product-top { padding:14px 0 4px; }
.product-card { display:flex; flex-direction:column; gap:16px; }
.product-head { display:flex; gap:16px; align-items:center; flex-wrap:nowrap; }
.product-icon {
  width:92px; height:92px; border-radius:22px; object-fit:cover;
  background:#fff; border:1px solid var(--line-soft); flex:0 0 auto;
  box-shadow:0 16px 36px rgba(0,0,0,.35);
}
.product-info { flex:1 1 0; min-width:0; }
.product-info h2 { margin:0; font-size:26px; line-height:1.15; letter-spacing:-.02em; overflow-wrap:anywhere; }
.product-info .sub { color:var(--muted); font-size:13.5px; margin-top:5px; }
.product-price { font-size:22px; font-weight:800; margin-top:8px; }
.product-facts { display:flex; gap:8px; flex-wrap:wrap; }
.product-note { margin:0; color:var(--muted); font-size:14px; }
.product-actions { display:flex; gap:10px; flex-wrap:wrap; }
.product-actions .btn {
  flex:1 1 auto; min-height:44px; padding:10px 14px; font-size:14px;
}
.product-actions .btn.product-primary { flex-basis:100%; }
.product-actions .btn.ghost { flex:1 1 0; min-width:0; }
.app-meta { flex:1 1 210px; min-width:0; }
.app-name-row { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
.app-meta strong { font-size:18px; }
.badge {
  display:inline-flex; align-items:center; padding:3px 9px; border-radius:999px;
  background:rgba(59,130,246,.16); color:#bfdbfe; font-size:11px; font-weight:700;
}
.app-meta .sub { color:var(--muted); font-size:13px; margin-top:2px; }
.btn {
  display:inline-flex; align-items:center; justify-content:center; gap:8px;
  min-height:48px; padding:12px 22px; border-radius:14px;
  border:1px solid transparent; cursor:pointer; font:inherit;
  font-weight:700; font-size:15px; text-decoration:none; color:#fff;
  background:linear-gradient(135deg,#1d4ed8,#2563eb 48%,#3b82f6 100%);
  box-shadow:0 8px 26px rgba(37,99,235,.35);
  transition:filter .15s ease, transform .1s ease;
}
.btn:hover { filter:brightness(1.1); }
.btn:active { transform:translateY(1px); }
.btn.block { display:flex; width:100%; }
.btn.ghost {
  background:rgba(59,130,246,.08); border-color:var(--line);
  color:var(--text); box-shadow:none;
}
.btn.small { min-height:38px; padding:8px 14px; font-size:13px; border-radius:10px; }
.btn[disabled] { opacity:.55; cursor:default; }
.btn.copy-btn { -webkit-tap-highlight-color:transparent; touch-action:manipulation; }
.btn.copy-btn:active { transform:translateY(1px) scale(.96); }
.btn.copy-btn.copied {
  background:linear-gradient(135deg,#15803d,#22c55e); border-color:rgba(134,239,172,.85);
  color:#fff; box-shadow:0 0 0 4px rgba(34,197,94,.2), 0 8px 24px rgba(22,163,74,.35);
  animation:copyPop .32s ease;
}
.btn.copy-btn.copy-error {
  background:linear-gradient(135deg,#991b1b,#dc2626); border-color:rgba(252,165,165,.8);
  animation:copyPop .32s ease;
}
@keyframes copyPop {
  0% { transform:scale(1); }
  45% { transform:scale(1.07); }
  100% { transform:scale(1); }
}
.toast {
  position:fixed; left:50%; bottom:86px; z-index:120; max-width:calc(100vw - 32px);
  transform:translate(-50%,14px); opacity:0; pointer-events:none;
  padding:11px 18px; border-radius:999px; font-size:14px; font-weight:700;
  color:#dcfce7; background:rgba(8,20,16,.96); border:1px solid rgba(74,222,128,.65);
  box-shadow:0 14px 40px rgba(0,0,0,.45);
  transition:opacity .2s ease, transform .2s ease;
}
.toast.show { opacity:1; transform:translate(-50%,0); }
.toast.error { color:#fee2e2; border-color:rgba(248,113,113,.65); background:rgba(32,10,10,.96); }
.step-block { padding:24px 0; border-top:1px solid var(--line); }
.step-block:first-of-type { border-top:none; padding-top:0; }
.wizard-progress { display:flex; align-items:center; gap:10px; margin:0 0 16px; }
.wizard-progress-track {
  flex:1; height:6px; border-radius:999px; overflow:hidden;
  background:rgba(96,165,250,.16);
}
.wizard-progress-fill {
  height:100%; width:12.5%; border-radius:999px;
  background:linear-gradient(90deg,#f97316,#fb923c);
  transition:width .25s ease;
}
.wizard-progress-text { font-size:12px; font-weight:700; color:#bfdbfe; white-space:nowrap; }
.wizard-step[hidden] { display:none; }
.wizard-step { padding:0; border-top:none; }
.wizard-nav {
  display:flex; align-items:center; gap:10px;
  margin-top:22px; padding-top:18px; border-top:1px solid var(--line);
}
.wizard-icon-btn {
  flex:0 0 48px; width:48px; height:48px; padding:0;
  display:inline-flex; align-items:center; justify-content:center;
  border:1px solid var(--line); border-radius:14px;
  background:rgba(59,130,246,.08); color:#dbeafe; cursor:pointer;
  -webkit-tap-highlight-color:transparent; touch-action:manipulation;
  transition:border-color .15s ease, color .15s ease, background .15s ease, transform .1s ease;
}
.wizard-icon-btn:hover:not(:disabled) {
  border-color:#3b82f6; color:#fff; background:rgba(59,130,246,.16);
}
.wizard-icon-btn:active:not(:disabled) { transform:translateY(1px); }
.wizard-icon-btn:disabled { opacity:.3; cursor:default; }
.wizard-icon-btn svg { width:22px; height:22px; flex:0 0 auto; }
.wizard-next {
  flex:1; min-height:54px; padding:12px 18px;
  display:inline-flex; align-items:center; justify-content:center; gap:10px;
  border:none; border-radius:16px; cursor:pointer;
  font:inherit; font-size:17px; font-weight:800; letter-spacing:-.01em;
  color:#1b1005; background:linear-gradient(135deg,#f97316,#fb923c);
  box-shadow:0 10px 26px rgba(249,115,22,.34);
  -webkit-tap-highlight-color:transparent; touch-action:manipulation;
  transition:filter .15s ease, transform .1s ease;
}
.wizard-next:hover { filter:brightness(1.06); }
.wizard-next:active { transform:translateY(1px); }
.wizard-next svg { width:20px; height:20px; flex:0 0 auto; }
.step-head { display:flex; gap:14px; align-items:flex-start; }
.step-num {
  width:40px; height:40px; border-radius:12px; flex:0 0 auto;
  background:linear-gradient(145deg,#1d4ed8,#3b82f6);
  color:#fff; font-weight:800; font-size:18px;
  display:flex; align-items:center; justify-content:center;
  box-shadow:0 6px 18px rgba(37,99,235,.32);
}
.step-head h3 { margin:0 0 4px; font-size:18px; line-height:1.3; }
.step-head p { margin:0; color:var(--muted); font-size:14px; }
.step-body { margin-top:14px; padding-left:54px; }
.step-visual { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px; margin-top:16px; }
.phone-mock {
  border:1px solid var(--line); border-radius:16px;
  background:linear-gradient(180deg,rgba(10,21,40,.95),rgba(4,10,20,.95));
  padding:12px; min-height:142px;
}
.phone-top { height:17px; display:flex; justify-content:center; margin-bottom:8px; }
.phone-top:before { content:""; width:40px; height:5px; border-radius:99px; background:#223756; }
.phone-screen {
  border:1px solid var(--line); border-radius:12px;
  padding:10px; text-align:center; font-size:11px;
  color:var(--muted); background:rgba(6,13,26,.8);
}
.phone-screen .mock-title { color:var(--text); font-weight:700; font-size:12px; margin-bottom:4px; }
.mock-btn {
  margin-top:8px; padding:6px 8px; border-radius:8px;
  background:#2563eb; color:#fff; font-weight:700; font-size:10px; display:block;
}
.mock-btn.outline { background:transparent; border:1px solid #3b82f6; color:#93c5fd; }
.mock-caption { margin-top:7px; font-size:11px; color:var(--muted); line-height:1.35; }
.guide-gallery {
  display:grid; grid-template-columns:repeat(auto-fit,minmax(130px,1fr));
  gap:14px; margin-top:16px; align-items:start;
}
.guide-shot { margin:0; min-width:0; }
.guide-shot img {
  width:100%; height:auto; display:block; border-radius:16px;
  border:1px solid var(--line); background:#07101f;
  box-shadow:0 12px 28px rgba(0,0,0,.35);
}
.guide-shot figcaption { margin-top:8px; color:var(--muted); font-size:12.5px; line-height:1.4; }
.step-detail-list { margin:10px 0 0; padding-left:18px; color:var(--muted); font-size:14px; }
.step-detail-list li { margin:4px 0; }
.cred-account-title { font-size:13px; font-weight:700; color:#bfdbfe; margin:12px 0 6px; line-height:1.4; }
.cred-account-title:first-child { margin-top:0; }
.cred-box {
  border:1px solid var(--line); border-radius:16px;
  background:rgba(5,11,22,.76); padding:14px 16px; margin:10px 0 0;
}
.cred-box label {
  display:block; font-size:11px; letter-spacing:.1em;
  text-transform:uppercase; color:var(--muted); margin-bottom:6px; font-weight:700;
}
.cred-row { display:flex; gap:8px; align-items:center; }
.cred-row input {
  flex:1; min-width:0; background:rgba(3,6,13,.85);
  color:var(--text); border:1px solid var(--line); border-radius:10px;
  padding:11px 12px; font:inherit; font-size:15px;
}
.code-panel {
  text-align:center; border:1px dashed #31558f; border-radius:16px;
  padding:18px; margin:12px 0 0; background:rgba(37,99,235,.08);
}
.code-panel .label { font-size:11px; letter-spacing:.12em; color:var(--muted); font-weight:700; }
.code-account { font-size:13px; color:#bfdbfe; margin:3px 0 0; word-break:break-all; }
.code-value { font-size:34px; font-weight:800; letter-spacing:.2em; color:#93c5fd; min-height:46px; margin:6px 0; line-height:1.2; }
.code-waiting { display:none; flex-direction:column; align-items:center; gap:8px; padding:8px 0 4px; }
.code-panel.is-waiting .code-waiting { display:flex; }
.code-panel.is-waiting .code-value,
.code-panel.is-waiting .code-hint,
.code-panel.is-waiting .code-request-wrap { display:none; }
.code-spinner {
  width:38px; height:38px; border-radius:50%;
  border:3px solid rgba(251,146,60,.22); border-top-color:#fb923c;
  animation:codeSpin .85s linear infinite;
}
@keyframes codeSpin { to { transform:rotate(360deg); } }
.code-waiting-title { font-size:16px; font-weight:700; color:var(--text); }
.code-timer { font-size:13px; font-weight:700; color:#fdba74; font-variant-numeric:tabular-nums; }
.review-card { background:rgba(8,18,36,.86); border:1px solid var(--line); border-radius:18px; padding:18px 20px; margin:0 0 16px; }
.review-card h3 { margin:0 0 4px; font-size:17px; }
.review-card .hint { color:var(--muted); font-size:13px; margin-bottom:12px; }
.review-grid { display:flex; flex-wrap:wrap; gap:8px; margin:8px 0 12px; }
.chip {
  border:1px solid var(--line); border-radius:999px;
  background:rgba(59,130,246,.06); color:var(--text);
  padding:8px 13px; font:inherit; font-size:13px; cursor:pointer;
}
.chip:hover { border-color:#31558f; }
.chip.active { background:rgba(59,130,246,.28); border-color:#3b82f6; color:#fff; }
.review-card textarea, .review-card input[type=text] {
  width:100%; margin:5px 0 12px; background:rgba(3,6,13,.82);
  color:var(--text); border:1px solid var(--line); border-radius:10px;
  padding:10px 12px; font:inherit; font-size:14px;
}
.review-card textarea { min-height:76px; resize:vertical; }
.link-box { display:none; margin-top:12px; padding:16px; border:1px solid var(--line); border-radius:16px; background:rgba(3,6,13,.8); text-align:center; }
.qr-caption { color:var(--muted); font-size:13px; margin-bottom:10px; }
.qr-image {
  width:min(220px, 70vw); height:auto; display:block; margin:0 auto 12px;
  background:#fff; padding:10px; border-radius:14px;
  box-shadow:0 10px 28px rgba(0,0,0,.35);
}
.link-url-label { color:var(--muted); font-size:12px; margin-bottom:4px; }
.order-link {
  display:inline-block; max-width:100%; color:#93c5fd; font-size:13px;
  word-break:break-all; text-decoration:none;
}
.order-link:hover { text-decoration:underline; }
.help-card { display:flex; align-items:center; justify-content:space-between; gap:16px; flex-wrap:wrap; }
.help-card p { margin:4px 0 0; color:var(--muted); font-size:14px; }
.help-orb {
  width:46px; height:46px; border-radius:50%; flex:0 0 auto;
  background:radial-gradient(circle at 35% 30%,#bfdbfe,#3b82f6 55%,#1e3a8a);
  box-shadow:0 0 26px rgba(59,130,246,.5); display:flex; align-items:center; justify-content:center; font-size:21px;
}
.footer { border-top:1px solid var(--line); margin-top:28px; padding-top:20px; color:var(--muted); font-size:12px; display:flex; flex-wrap:wrap; justify-content:space-between; gap:10px; }
.footer-left strong { color:var(--text); }
.footer a { color:var(--muted); text-decoration:none; margin-right:12px; }
.notice { border-color:var(--line); }
.notice .warnbox {
  border:1px solid rgba(251,191,36,.38); background:rgba(120,74,15,.22);
  color:#fde68a; border-radius:14px; padding:13px 14px; font-size:14px;
}
.pill-gray { display:inline-flex; padding:4px 11px; border-radius:999px; background:rgba(138,160,196,.12); border:1px solid var(--line); color:var(--muted); font-size:12px; }
@media (max-width:720px) {
  .topbar-inner { padding:8px 14px; min-height:60px; gap:10px; }
  .brand { font-size:19px; gap:9px; }
  .brand-mark { width:36px; height:36px; }
  .nav { gap:8px; font-size:14px; }
  .nav a { font-size:14px; padding:0 2px; }
  .nav .nav-primary { font-size:15px; padding:7px 11px; }
  .nav a.optional { display:none; }
  .container { padding:0 14px 44px; }
  .page-hero { padding:24px 0 18px; }
  .page-hero h1 { font-size:29px; }
  .hero-art { width:74px; height:74px; border-radius:20px; font-size:34px; }
  .card { padding:18px; border-radius:18px; }
  .success-card h2 { font-size:23px; }
  .step-body { padding-left:0; }
  .review-card { margin-left:0; }
  .wizard-nav { gap:8px; margin-top:18px; padding-top:16px; }
  .wizard-icon-btn { flex-basis:46px; width:46px; height:46px; border-radius:13px; }
  .wizard-next { min-height:52px; padding:11px 14px; font-size:16px; border-radius:15px; }
  .step-visual { grid-template-columns:1fr; margin-left:0; }
  .phone-mock { min-height:0; }
  .guide-gallery { gap:10px; }
  .guide-shot figcaption { font-size:12px; }
  .app-row .btn { width:100%; }
  .product-icon { width:84px; height:84px; border-radius:20px; }
  .product-info h2 { font-size:23px; }
}
@media (max-width:360px) {
  .topbar-inner { padding:8px 10px; gap:6px; }
  .brand { font-size:17px; gap:7px; }
  .brand-mark { width:32px; height:32px; border-radius:10px; }
  .nav { gap:4px; }
  .nav a { font-size:13px; }
  .nav .nav-primary { font-size:14px; padding:6px 9px; }
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation-duration:.01ms !important;
    animation-iteration-count:1 !important;
    transition-duration:.01ms !important;
    scroll-behavior:auto !important;
  }
}
"""


def _e(value, quote_attr: bool = True) -> str:
    return html.escape(str(value if value is not None else ""), quote=quote_attr)


def _base_url(request: web.Request, settings: Settings) -> str:
    if settings.public_base_url:
        return settings.public_base_url.rstrip("/")
    return str(request.url.origin()).rstrip("/")


def _link_expired(order, settings: Settings) -> bool:
    paid = parse_iso(order["paid_at"]) if order["paid_at"] else None
    if not paid:
        return False
    return utcnow() > paid + timedelta(hours=int(settings.link_ttl_hours))


def _link_expires_text(order, settings: Settings) -> str:
    paid = parse_iso(order["paid_at"]) if order["paid_at"] else None
    if not paid:
        return ""
    return format_dt((paid + timedelta(hours=int(settings.link_ttl_hours))).isoformat())


def _normalize_support_url(value: str) -> str:
    raw = (value or "").strip()
    if is_http_url(raw):
        return raw
    if raw.startswith("@"):
        return "https://t.me/" + raw[1:]
    if raw.startswith("t.me/"):
        return "https://" + raw
    return ""


def _support_url(content: Content, settings: Settings, bot_username: str = "") -> str:
    for value in (content.support_url, settings.support_url):
        url = _normalize_support_url(value)
        if url:
            return url
    username = str(bot_username or "").strip().lstrip("@")
    if username:
        return f"https://t.me/{username}"
    return ""


def _product_icon_url(product) -> str:
    sku = "".join(
        ch for ch in str(product["sku"] or "").lower() if ch.isalnum() or ch in "-_"
    )
    icons_dir = Path(__file__).resolve().parent / "static" / "app_icons"
    if sku and (icons_dir / f"{sku}.png").is_file():
        return f"/static/app_icons/{quote(sku)}.png"
    return "/static/app_icons/_default.png"


def _product_path(product) -> str:
    return f"/catalog/{quote(str(product['sku'] or ''))}"


def _qr_svg(data: str) -> str:
    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        border=2,
        box_size=10,
    )
    qr.add_data(str(data))
    qr.make(fit=True)
    matrix = qr.get_matrix()
    size = len(matrix)
    segments: list[str] = []
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            if dark:
                segments.append(f"M{x} {y}h1v1h-1z")
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
        'shape-rendering="crispEdges">'
        f'<rect width="{size}" height="{size}" fill="#ffffff"/>'
        f'<path d="{"".join(segments)}" fill="#071021"/>'
        '</svg>'
    )


def _apple_account_for_item(item, settings: Settings) -> tuple[str, str]:
    sku = ""
    try:
        sku = str(item["sku"] or "").strip().lower()
    except (KeyError, IndexError):
        sku = ""
    if sku:
        account = settings.apple_id_accounts.get(sku)
        if account and (account[0] or "").strip():
            return account[0].strip(), account[1] or ""
    return (settings.apple_id_login or "").strip(), settings.apple_id_password or ""


def _brand_mark(brand: str) -> str:
    clean = "".join(ch for ch in (brand or "SL") if ch.isalnum())
    return (clean[:2] or "SL").upper()


def _app_icon_letter(name: str) -> str:
    clean = (name or "?").strip()
    return clean[:1].upper() if clean else "?"


def _page(
    title: str,
    body: str,
    settings: Settings,
    content: Content,
    *,
    active: str = "",
    bot_username: str = "",
) -> str:
    brand = _e(content.brand_name)
    support_url = _support_url(content, settings, bot_username)
    support_nav = (
        f'<a href="{_e(support_url)}" target="_blank" rel="noopener">Поддержка</a>'
        if support_url
        else ""
    )
    footer_links = [
        '<a href="/catalog">Каталог</a>',
        '<a href="/prices">Цены</a>',
        '<a href="/guides">Инструкции</a>',
    ]
    if is_http_url(content.privacy_url):
        footer_links.append('<a href="/privacy">Политика конфиденциальности</a>')
    if is_http_url(content.terms_url):
        footer_links.append('<a href="/terms">Пользовательское соглашение</a>')
    if support_url:
        footer_links.append(f'<a href="{_e(support_url)}" target="_blank" rel="noopener">Поддержка</a>')
    support_note = (
        ' · Поддержка: тикет-система в Telegram-боте' if support_url else ''
    )
    return f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#03060d">
<title>{_e(title)} — {brand}</title>
<style>{BASE_CSS}</style>
</head>
<body>
<div class="browser-top-cover" aria-hidden="true"></div>
<header class="topbar">
  <div class="topbar-inner">
    <a class="brand" href="/">
      <span class="brand-mark">{_e(_brand_mark(content.brand_name))}</span>
      <span>{brand}</span>
    </a>
    <nav class="nav">
      <a class="nav-primary" href="/catalog">Каталог</a>
      <a class="optional" href="/prices">Цены</a>
      <a class="optional" href="/guides">Инструкции</a>
      {support_nav}
    </nav>
  </div>
</header>
<main class="container">
  {body}
  <footer class="footer">
    <div class="footer-left"><strong>{brand}</strong> · {_e(content.support_hours)}{support_note}</div>
    <div>{"".join(footer_links)}</div>
  </footer>
</main>
</body>
</html>"""


LEGAL_DIR = Path(__file__).resolve().parent / "data" / "legal"


def _legal_page(
    name: str,
    title: str,
    settings: Settings,
    content: Content,
    *,
    bot_username: str = "",
) -> str:
    path = LEGAL_DIR / f"{name}.html"
    if not path.is_file():
        return ""
    body = f'<div class="card">{path.read_text(encoding="utf-8")}</div>'
    return _page(title, body, settings, content, bot_username=bot_username)


def _home_page(
    db: Database, settings: Settings, content: Content, *, bot_username: str = ""
) -> str:
    products = db.list_products(active_only=True)
    cards = []
    for product in products:
        hit = '<span class="badge">Хит</span>' if product["is_hit"] else ""
        masked = product["masked_name"] or product["name"]
        ios_min = str(product["ios_min"] or "").strip()
        meta = " · ".join(part for part in (ios_min, money(product["price_rub"])) if part)
        cards.append(
            f'<a class="app-row app-link" href="{_e(_product_path(product))}" style="margin:10px 0">'
            f'<img class="app-icon app-icon-img" src="{_e(_product_icon_url(product))}" alt="" loading="lazy">'
            '<div class="app-meta">'
            f'<div class="app-name-row"><strong>{_e(product["name"])}</strong>{hit}</div>'
            f'<div class="sub">На телефоне: «{_e(masked)}»</div>'
            f'<div class="sub">{_e(meta)}</div>'
            '</div>'
            '<span class="app-open" aria-hidden="true">›</span>'
            '</a>'
        )
    support_url = _support_url(content, settings, bot_username)
    bot_button = (
        f'<a class="btn" href="{_e(support_url)}" target="_blank" rel="noopener">Открыть Telegram-бот</a>'
        if support_url
        else ""
    )
    support_button = (
        f'<a class="btn" href="{_e(support_url)}" target="_blank" rel="noopener">Открыть бота и написать в поддержку</a>'
        if support_url
        else ""
    )
    body = (
        '<section class="page-hero">'
        '<h1>Приложения для iPhone,<br>которых нет в App&nbsp;Store</h1>'
        '<div class="hero-art">✦</div>'
        '</section>'
        '<div class="card">'
        '<h2 style="margin:0 0 10px;font-size:22px">Установка на iPhone без компьютера и джейлбрейка</h2>'
        '<p class="muted" style="margin:0 0 16px;color:var(--muted);font-size:14px">'
        'После оплаты в Telegram-боте откроется персональная страница заказа: установочная ссылка, '
        'данные Apple ID, код подтверждения и пошаговая инструкция.</p>'
        f'<div style="display:flex;gap:10px;flex-wrap:wrap">{bot_button}'
        '<a class="btn ghost" href="#catalog">Смотреть каталог</a>'
        '<a class="btn ghost" href="/prices">Цены и тарифы</a></div>'
        '</div>'
        '<div class="card" id="support-contact">'
        '<div class="section-title">Поддержка</div>'
        '<p class="muted" style="margin:0 0 12px;color:var(--muted);font-size:14px">'
        'Поддержка работает через тикет-систему в Telegram-боте: создайте обращение, '
        'и ответ придёт в этот же чат.</p>'
        f'{support_button}'
        '</div>'
        '<div class="card" id="catalog">'
        '<div class="section-title">Каталог приложений</div>'
        f'{"".join(cards) or "<p class=muted>Каталог пока пуст.</p>"}'
        '</div>'
    )
    return _page("Приложения для iPhone", body, settings, content, bot_username=bot_username)


def _prices_page(
    db: Database, settings: Settings, content: Content, *, bot_username: str = ""
) -> str:
    products = db.list_products(active_only=True)
    rows = []
    for product in products:
        name = str(product["name"] or "Приложение")
        hit = '<span class="badge">Хит</span>' if product["is_hit"] else ""
        masked = str(product["masked_name"] or product["name"] or "")
        ios_min = str(product["ios_min"] or "").strip()
        meta_parts = []
        if ios_min:
            meta_parts.append(ios_min)
        if masked and masked != name:
            meta_parts.append(f'На телефоне: «{masked}»')
        meta = " · ".join(meta_parts) or "Актуальная версия"
        rows.append(
            f'<a class="app-row app-link" href="{_e(_product_path(product))}" style="margin:10px 0">'
            f'<img class="app-icon app-icon-img" src="{_e(_product_icon_url(product))}" alt="" loading="lazy">'
            '<div class="app-meta">'
            f'<div class="app-name-row"><strong>{_e(name)}</strong>{hit}</div>'
            f'<div class="sub">{_e(meta)}</div>'
            '</div>'
            f'<div style="font-weight:700;color:#f2e1e6;white-space:nowrap;padding-left:8px">'
            f'{_e(money(product["price_rub"]))}</div>'
            '</a>'
        )
    support_url = _support_url(content, settings, bot_username)
    support_button = (
        f'<a class="btn" href="{_e(support_url)}" target="_blank" rel="noopener">Открыть бота и написать в поддержку</a>'
        if support_url
        else ""
    )
    body = (
        '<section class="page-hero">'
        '<h1>Цены и тарифы</h1>'
        '<div class="hero-art">₽</div>'
        '</section>'
        '<div class="card">'
        '<div class="section-title">Актуальные цены</div>'
        '<p class="muted" style="margin:0 0 14px;color:var(--muted);font-size:14px">'
        'Оплата разовая за выбранные приложения. Итоговая сумма, скидки и промокоды '
        'отображаются в корзине Telegram-бота.</p>'
        f'{"".join(rows) or "<p class=muted>Каталог пока пуст.</p>"}'
        '</div>'
        '<div class="card">'
        '<h2 style="margin:0 0 10px;font-size:20px">Оплата и поддержка</h2>'
        '<p class="muted" style="margin:0 0 14px;color:var(--muted);font-size:14px">'
        'Оплата принимается через защищённые платёжные сервисы; на сайте указаны актуальные цены. '
        'Поддержка — через тикет-систему в Telegram-боте.</p>'
        f'<div style="display:flex;gap:10px;flex-wrap:wrap">{support_button}</div>'
        '</div>'
    )
    return _page("Цены и тарифы", body, settings, content, bot_username=bot_username)


def _order_not_found_page(
    settings: Settings, content: Content, *, bot_username: str = ""
) -> str:
    support_url = _support_url(content, settings, bot_username)
    support_button = (
        f'<a class="btn" href="{_e(support_url)}" target="_blank" rel="noopener">Написать в поддержку</a>'
        if support_url
        else '<span class="muted">Напишите в поддержку в Telegram-боте, из которого пришёл заказ.</span>'
    )
    body = (
        '<div class="card success-card">'
        '<div class="success-icon" style="color:#fbbf24;background:rgba(251,191,36,.1);border-color:rgba(251,191,36,.3)">?</div>'
        '<h2>Заказ не найден</h2>'
        '<p>Проверьте ссылку или напишите в поддержку.</p>'
        f'<div style="margin-top:16px">{support_button}</div>'
        '</div>'
    )
    return _page("Заказ не найден", body, settings, content, bot_username=bot_username)


def _catalog_product_page(
    db: Database,
    product,
    settings: Settings,
    content: Content,
    *,
    bot_username: str = "",
) -> str:
    support_url = _support_url(content, settings, bot_username)
    category = (
        db.get_category(int(product["category_id"]))
        if product["category_id"] is not None
        else None
    )
    name = str(product["name"] or "Приложение")
    icon_url = _product_icon_url(product)
    masked = str(product["masked_name"] or "").strip()
    version = str(product["version"] or "").strip()
    ios_min = str(product["ios_min"] or "").strip()
    category_title = str(category["title"] if category is not None else "").strip()
    hit = '<span class="badge">Хит</span>' if product["is_hit"] else ""
    sub_parts = [part for part in (category_title, f"Версия {version}" if version else "") if part]
    facts: list[str] = []
    if ios_min:
        facts.append(f'<span class="pill-gray">📱 {_e(ios_min)}</span>')
    if masked and masked != name:
        facts.append(f'<span class="pill-gray">На телефоне: «{_e(masked)}»</span>')
    actions: list[str] = []
    if support_url:
        actions.append(
            f'<a class="btn product-primary" href="{_e(support_url)}" target="_blank" rel="noopener">'
            "Открыть Telegram-бота</a>"
        )
    actions.append('<a class="btn ghost" href="/guides">Инструкция</a>')
    actions.append('<a class="btn ghost" href="/catalog">← В каталог</a>')
    note = str(product["note"] or "").strip()
    if note and masked and note.casefold() == f"на телефоне: «{masked}»".casefold():
        note = ""
    note_html = f'<p class="product-note">{_e(note)}</p>' if note else ""
    body = (
        '<div class="product-top"><a class="back-link" href="/catalog">← Весь каталог</a></div>'
        '<div class="card product-card">'
        '<div class="product-head">'
        f'<img class="product-icon" src="{_e(icon_url)}" alt="{_e(name)}">'
        '<div class="product-info">'
        f'<div class="app-name-row"><h2>{_e(name)}</h2>{hit}</div>'
        + (f'<div class="sub">{_e(" · ".join(sub_parts))}</div>' if sub_parts else "")
        + f'<div class="product-price">{_e(money(product["price_rub"]))}</div>'
        '</div></div>'
        + (f'<div class="product-facts">{"".join(facts)}</div>' if facts else "")
        + note_html
        + f'<div class="product-actions">{"".join(actions)}</div>'
        '</div>'
    )
    return _page(
        f"{name} — каталог", body, settings, content, bot_username=bot_username
    )


def _phone_mock(title: str, button: str, caption: str, ghost: bool = False) -> str:
    cls = "mock-btn outline" if ghost else "mock-btn"
    return (
        '<div class="phone-mock">'
        '<div class="phone-top"></div>'
        '<div class="phone-screen">'
        f'<div class="mock-title">{title}</div>'
        f'<span class="{cls}">{button}</span>'
        '</div>'
        f'<div class="mock-caption">{caption}</div>'
        '</div>'
    )


def _guide_gallery(step: str, shots: list[tuple[str, str]]) -> str:
    figures = []
    for filename, caption in shots:
        figures.append(
            '<figure class="guide-shot">'
            f'<img src="/static/guide/{_e(step)}/{_e(filename)}" alt="{_e(caption)}" loading="lazy">'
            f'<figcaption>{_e(caption)}</figcaption>'
            '</figure>'
        )
    return '<div class="guide-gallery">' + "".join(figures) + '</div>'


def _review_block() -> str:
    return (
        '<div class="review-card review">'
        '<h3>Как вам SmartlifeApp?</h3>'
        '<div class="hint">Пока приложение загружается, поделитесь впечатлениями.</div>'
        '<div style="font-weight:700;font-size:14px;margin-bottom:6px">Оцените нас</div>'
        '<div class="review-grid" id="rating-row">'
        '<button type="button" class="chip" onclick="setRating(this)">1 ★</button>'
        '<button type="button" class="chip" onclick="setRating(this)">2 ★</button>'
        '<button type="button" class="chip" onclick="setRating(this)">3 ★</button>'
        '<button type="button" class="chip" onclick="setRating(this)">4 ★</button>'
        '<button type="button" class="chip" onclick="setRating(this)">5 ★</button>'
        '</div>'
        '<div style="font-weight:700;font-size:14px;margin-bottom:6px">Откуда вы о нас узнали?</div>'
        '<div class="review-grid" id="source-row">'
        '<button type="button" class="chip" onclick="pickSource(this)">Instagram</button>'
        '<button type="button" class="chip" onclick="pickSource(this)">TikTok</button>'
        '<button type="button" class="chip" onclick="pickSource(this)">YouTube</button>'
        '<button type="button" class="chip" onclick="pickSource(this)">ВКонтакте</button>'
        '<button type="button" class="chip" onclick="pickSource(this)">Telegram</button>'
        '<button type="button" class="chip" onclick="pickSource(this)">Друзья или знакомые</button>'
        '<button type="button" class="chip" onclick="pickSource(this)">Поиск в интернете</button>'
        '<button type="button" class="chip" onclick="pickSource(this)">Авито</button>'
        '<button type="button" class="chip" onclick="pickSource(this)">Другое</button>'
        '</div>'
        '<div style="font-weight:700;font-size:14px;margin-bottom:4px">Что понравилось или что нам улучшить? <span class="muted" style="font-weight:400">— по желанию</span></div>'
        '<textarea placeholder="Например: всё быстро, спасибо!"></textarea>'
        '<div style="font-weight:700;font-size:14px;margin-bottom:4px">Как вас подписать? <span class="muted" style="font-weight:400">— по желанию</span></div>'
        '<input type="text" placeholder="Например: Анна">'
        '<div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">'
        '<button type="button" class="btn small" onclick="submitReview(this)">Отправить</button>'
        '<span class="muted" style="font-size:13px">Спасибо за отзыв!</span>'
        '</div>'
        '</div>'
    )


def _order_page(
    request: web.Request,
    order,
    items: list,
    settings: Settings,
    content: Content,
    *,
    bot_username: str = "",
) -> str:
    base = _base_url(request, settings)
    token = str(order["public_token"])
    order_id = int(order["id"])
    expired = _link_expired(order, settings)
    expires_text = _link_expires_text(order, settings)
    status = str(order["status"])
    support_url = _support_url(content, settings, bot_username)

    if status != "paid":
        status_text = "ожидает оплаты" if status == "pending" else "отменён"
        body = (
            '<section class="page-hero"><h1>Заказ</h1><div class="hero-art">⌛</div></section>'
            '<div class="card success-card">'
            f'<h2>Заказ #{order_id}</h2>'
            f'<div class="order-pill">{_e(status_text)}</div>'
            '<p>Если вы только что оплатили, подождите несколько секунд и обновите страницу.</p>'
            '</div>'
        )
        return _page(
            f"Заказ #{order_id}", body, settings, content, bot_username=bot_username
        )

    parts: list[str] = []
    parts.append(
        '<section class="page-hero"><h1>Готово к установке</h1><div class="hero-art" style="color:#86efac">✓</div></section>'
        '<div class="card success-card">'
        '<div class="success-icon">✓</div>'
        '<h2>Заказ оплачен</h2>'
        f'<div class="order-pill">#{order_id}</div>'
        '<p>Сохраните этот номер для обращения в поддержку. Спасибо! Ваши персональные установочные ссылки готовы.</p>'
        f'<p>Ссылка на установку действует {int(settings.link_ttl_hours)} ч.'
        + (f' — до {_e(expires_text)}.' if expires_text else '.')
        + ' После этого доступ к установке закрывается (данные заказа остаются у поддержки). Ссылку на эту страницу можно открыть с любого устройства.</p>'
        '</div>'
    )
    parts.append(
        '<div class="warn-card">'
        '<div class="warn-icon">⚡</div>'
        '<div><h3>Отключите VPN на iPhone</h3>'
        '<p>С включённым VPN установка приложений и загрузка страниц идут заметно медленнее, а Apple может не показать код подтверждения. На время установки выключите VPN: Настройки → VPN → выкл.</p></div>'
        '</div>'
    )

    if expired:
        support_button = (
            f'<a class="btn" href="{_e(support_url)}" target="_blank" rel="noopener">Написать в поддержку</a>'
            if support_url
            else '<span class="muted">Напишите в поддержку в Telegram-боте, из которого пришёл заказ.</span>'
        )
        parts.append(
            '<div class="card notice"><div class="warnbox">Срок действия установочной ссылки истёк. '
            f'Напишите в поддержку и укажите номер заказа #{order_id}.</div>'
            f'<div style="margin-top:14px">{support_button}</div></div>'
        )
        return _page(
            f"Заказ #{order_id}",
            "".join(parts),
            settings,
            content,
            bot_username=bot_username,
        )

    # Установка приложений
    app_rows = []
    for item in items:
        pid = int(item["product_id"])
        install_url = f"{base}/download/{quote(token)}/{pid}"
        masked = item["masked_name"] or item["name"]
        version = str(item["version"] or "")
        app_rows.append(
            '<div class="app-row">'
            f'<div class="app-icon">{_e(_app_icon_letter(item["name"]))}</div>'
            '<div class="app-meta">'
            f'<div class="app-name-row"><strong>{_e(item["name"])}</strong>'
            + (f'<span class="badge">v{_e(version)}</span>' if version else "")
            + '</div>'
            f'<div class="sub">На телефоне: «{_e(masked)}»</div>'
            + (f'<div class="sub">{_e(item["ios_min"])}</div>' if item["ios_min"] else "")
            + '</div>'
            f'<a class="btn" href="{_e(install_url)}">📲 Установить</a>'
            '</div>'
        )
    parts.append(
        '<div class="card"><div class="section-title">Установка приложений</div>'
        + "".join(app_rows)
        + '</div>'
    )

    # Инструкция в формате AppFinder
    account_groups = [
        group for group in group_items_by_apple_account(items, settings) if group.login
    ]
    credential_blocks: list[str] = []
    code_blocks: list[str] = []
    for index, group in enumerate(account_groups):
        labels: list[str] = []
        for item in group.items:
            masked = str(item["masked_name"] or item["name"] or "").strip()
            label = f"«{item['name']}»"
            if masked and masked != item["name"]:
                label += f" (на телефоне «{masked}»)"
            labels.append(label)
        prefix = "Для приложения " if len(labels) == 1 else "Для приложений: "
        credential_blocks.append(
            f'<div class="cred-account-title">{prefix}{_e(", ".join(labels), quote_attr=False)}</div>'
            '<div class="cred-box"><label>Apple ID (логин)</label><div class="cred-row">'
            f'<input id="apple-login-{index}" type="text" value="{_e(group.login)}" readonly>'
            f'<button type="button" class="btn ghost small copy-btn" onclick="copyValue(\'apple-login-{index}\', this, \'Apple ID скопирован\')">Скопировать</button>'
            '</div></div>'
        )
        if group.password:
            credential_blocks.append(
                '<div class="cred-box"><label>Пароль</label><div class="cred-row">'
                f'<input id="apple-password-{index}" type="password" value="{_e(group.password)}" readonly>'
                f'<button type="button" class="btn ghost small" onclick="togglePassword(\'apple-password-{index}\', this)">👁️</button>'
                f'<button type="button" class="btn ghost small copy-btn" onclick="copyValue(\'apple-password-{index}\', this, \'Пароль скопирован\')">Скопировать</button>'
                '</div></div>'
            )
        code_blocks.append(
            f'<div class="code-panel" data-account-key="{_e(group.key)}">'
            f'<div class="label">КОД ПОДТВЕРЖДЕНИЯ · {_e(", ".join(labels), quote_attr=False)}</div>'
            f'<div class="code-account">Apple ID: {_e(group.login)}</div>'
            '<div class="code-value">Код ещё не запрошен</div>'
            f'<div class="code-hint muted" style="font-size:13px">Нажмите кнопку ниже, когда iPhone попросит код для этого Apple ID. Код действует {int(settings.code_ttl_minutes)} мин.</div>'
            '<div class="code-waiting" role="status" aria-live="polite">'
            '<span class="code-spinner" aria-hidden="true"></span>'
            '<div class="code-waiting-title">Ожидаем код…</div>'
            '<div class="code-timer">0 сек</div>'
            '</div>'
            '<div class="code-request-wrap" style="margin-top:12px"><button type="button" class="btn code-request-btn" onclick="requestCode(this)">🔑 Я отправил(-а) код</button></div>'
            '</div>'
        )
    if credential_blocks:
        credential_html = "".join(credential_blocks)
    else:
        credential_html = (
            '<div class="notice" style="margin-top:10px"><div class="warnbox">Apple ID для установки пока не настроен. '
            'Напишите в поддержку — менеджер поможет завершить установку и сообщит данные для входа.</div></div>'
        )
    code_html = "".join(code_blocks)

    steps: list[str] = []
    steps.append(
        '<div class="step-block"><div class="step-head"><div class="step-num">1</div>'
        '<div><h3>Перейдите по установочным ссылкам выше и загрузите ваши приложения</h3>'
        '<p>Дождитесь полной установки и после этого переходите к следующему шагу.</p></div></div>'
        '<div class="step-body">'
        + _guide_gallery("step-1", [
            ("1.webp", "На странице заказа нажмите «Установить» напротив нужного приложения"),
            ("2.webp", "На странице приложения нажмите «Установить на iPhone»"),
            ("3.webp", "Подтвердите установку — «Установить»"),
        ])
        + '</div></div>'
    )
    steps.append(
        '<div class="step-block"><div class="step-head"><div class="step-num">2</div>'
        '<div><h3>Откройте «Настройки» и перейдите в свой профиль</h3>'
        '<p>Как указано на скриншотах ниже.</p></div></div>'
        '<div class="step-body">'
        + _guide_gallery("step-2", [
            ("1.webp", "Откройте «Настройки» на главном экране"),
            ("2.webp", "Нажмите на свой профиль в самом верху"),
        ])
        + '</div></div>'
    )
    steps.append(
        '<div class="step-block"><div class="step-head"><div class="step-num">3</div>'
        '<div><h3>Откройте «Контент и покупки» и выполните выход со своего аккаунта App Store</h3>'
        '<p>Выходить из iCloud не нужно.</p></div></div>'
        '<div class="step-body">'
        + _guide_gallery("step-3", [
            ("1.webp", "Откройте раздел «Контент и покупки»"),
            ("2.webp", "Пролистайте в самый низ и нажмите «Выйти» (Sign Out)"),
            ("3.webp", "Подтвердите выход — Confirm"),
        ])
        + '</div></div>'
    )
    steps.append(
        '<div class="step-block"><div class="step-head"><div class="step-num">4</div>'
        '<div><h3>Повторно нажмите «Контент и покупки»</h3>'
        '<p>Выберите второй предложенный вариант — «Не Ваше имя?».</p></div></div>'
        '<div class="step-body">'
        + _guide_gallery("step-4", [
            ("1.webp", "Снова откройте «Контент и покупки»"),
            ("2.webp", "Выберите второй пункт — «Не Ваше имя?»"),
        ])
        + '</div></div>'
    )
    steps.append(
        '<div class="step-block"><div class="step-head"><div class="step-num">5</div>'
        '<div><h3>Введите выданный аккаунт Apple ID</h3>'
        '<p>Вы можете скопировать логин и пароль по кнопкам справа. Пароль скрыт под звёздочками — нажмите на 👁️, чтобы посмотреть его.</p></div></div>'
        f'<div class="step-body">{credential_html}</div></div>'
    )
    steps.append(
        '<div class="step-block"><div class="step-head"><div class="step-num">6</div>'
        '<div><h3>Получите код подтверждения</h3>'
        '<p>Если App Store попросит код Apple ID, нажмите кнопку под нужным Apple ID — мы пришлём код в течение пары минут. Когда код появится на странице, введите эти 6 цифр в окно Apple ID на iPhone.</p></div></div>'
        f'<div class="step-body">{code_html or "<p class=muted>Код подтверждения запрашивается через поддержку.</p>"}</div></div>'
    )
    steps.append(
        '<div class="step-block"><div class="step-head"><div class="step-num">7</div>'
        '<div><h3>Проверьте работоспособность приложений</h3>'
        '<p>Откройте установленные приложения с главного экрана. Если они открываются — установка завершена.</p></div></div>'
        '<div class="step-body">'
        + _guide_gallery("step-7", [
            ("1.webp", "Откройте установленные приложения с главного экрана"),
            ("2.webp", "Приложение открылось и работает — установка завершена"),
        ])
        + '</div></div>'
    )
    steps.append(
        '<div class="step-block"><div class="step-head"><div class="step-num">8</div>'
        '<div><h3>Вернитесь в свой основной аккаунт</h3>'
        '<p>Откройте «Контент и покупки», выйдите из выданного аккаунта, снова нажмите «Контент и покупки» и выберите первый вариант «Продолжить» — так вы вернётесь в свой аккаунт.</p></div></div>'
        '<div class="step-body">'
        + _guide_gallery("step-8", [
            ("1.webp", "Вернитесь в раздел «Контент и покупки»"),
            ("2.webp", "Нажмите «Выйти», чтобы покинуть выданный аккаунт"),
            ("3.webp", "Подтвердите выход"),
            ("4.webp", "Нажмите «Продолжить» — вы снова в своём аккаунте"),
        ])
        + '</div></div>'
    )
    total_steps = len(steps)
    wizard_steps: list[str] = []
    for index, step_html in enumerate(steps):
        attrs = f'class="step-block wizard-step" data-step="{index + 1}"'
        if index > 0:
            attrs += " hidden"
        wizard_steps.append(step_html.replace('<div class="step-block"', f'<div {attrs}', 1))
    steps_html = "".join(wizard_steps)
    order_url = f"{base}/payment/return?orderId={quote(token)}"
    qr_url = f"{base}/api/orders/{quote(token)}/qr.svg"
    parts.append(
        '<div class="card" id="wizard-card"><div class="section-title">Как установить приложения</div>'
        '<div class="wizard-progress">'
        f'<div class="wizard-progress-track" id="wizard-progress-track" role="progressbar" aria-label="Прогресс инструкции" aria-valuemin="1" aria-valuemax="{total_steps}" aria-valuenow="1">'
        '<div id="wizard-progress-fill" class="wizard-progress-fill"></div>'
        '</div>'
        f'<div id="wizard-counter" class="wizard-progress-text" aria-live="polite">Шаг 1 из {total_steps}</div>'
        '</div>'
        f'<div id="wizard-steps">{steps_html}</div>'
        '<div class="wizard-nav">'
        '<button type="button" class="wizard-icon-btn" id="wizard-home" onclick="wizardHome()" aria-label="К первому шагу" title="К первому шагу" disabled>'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 11.5 12 4l9 7.5"/><path d="M5 10.5V20h14v-9.5"/><path d="M9.5 20v-6h5v6"/></svg>'
        '</button>'
        '<button type="button" class="wizard-icon-btn" id="wizard-back" onclick="wizardBack()" aria-label="Назад" title="Назад" disabled>'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m15 5-7 7 7 7"/></svg>'
        '</button>'
        '<button type="button" class="wizard-next" id="wizard-next" onclick="wizardNext()">'
        '<span id="wizard-next-label">Далее</span>'
        '<svg id="wizard-next-arrow" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 5 7 7-7 7"/></svg>'
        '<svg id="wizard-next-check" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="display:none"><path d="m5 12 4.5 4.5L19 7"/></svg>'
        '</button>'
        '</div>'
        '<div style="margin-top:18px"><button type="button" class="btn ghost" id="other-device-btn" aria-expanded="false" onclick="toggleLinkBox()">📱 Открыть на другом устройстве</button>'
        '<div id="link-box" class="link-box">'
        '<div class="qr-caption">Наведите камеру другого iPhone на QR-код</div>'
        f'<img class="qr-image" src="{_e(qr_url)}" alt="QR-код страницы заказа">'
        '<div class="link-url-label">Или откройте ссылку:</div>'
        f'<a class="order-link" href="{_e(order_url)}" target="_blank" rel="noopener">{_e(order_url)}</a>'
        '</div></div>'
        '</div>'
    )
    parts.append(_review_block())

    # Дополнительные блоки: поддержка
    if support_url:
        support_block = (
            '<a class="btn" href="{url}" target="_blank" rel="noopener">Написать в поддержку</a>'
        ).format(url=_e(support_url))
    else:
        support_block = '<span class="muted">Напишите в поддержку в Telegram-боте, из которого пришёл заказ.</span>'
    parts.append(
        '<div class="card help-card">'
        '<div style="display:flex;gap:14px;align-items:center;min-width:220px;flex:1">'
        '<div class="help-orb">🤖</div>'
        '<div><div class="section-title" style="margin:0">Нужна помощь?</div>'
        '<p>Поможем с установкой, повторно пришлём ссылку или подскажем по коду подтверждения.</p></div>'
        '</div>'
        f'<div>{support_block}</div>'
        '</div>'
    )

    script = """<script>
const ORDER_TOKEN = __ORDER_TOKEN__;
const ORDER_URL = __ORDER_URL__;
function showToast(message, isError) {
  let toast = document.getElementById('copy-toast');
  if (!toast) {
    toast = document.createElement('div');
    toast.id = 'copy-toast';
    toast.className = 'toast';
    toast.setAttribute('role', 'status');
    toast.setAttribute('aria-live', 'polite');
    document.body.appendChild(toast);
  }
  toast.textContent = message;
  toast.classList.toggle('error', !!isError);
  toast.classList.add('show');
  clearTimeout(toast._hideTimer);
  toast._hideTimer = setTimeout(function(){ toast.classList.remove('show'); }, 1900);
}
async function copyValue(id, btn, successMessage) {
  const el = document.getElementById(id);
  if (!el) return;
  let ok = false;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(el.value);
      ok = true;
    }
  } catch (e) {}
  if (!ok) {
    try {
      const wasReadonly = el.readOnly;
      el.focus();
      el.readOnly = false;
      el.select();
      el.setSelectionRange(0, el.value.length);
      ok = document.execCommand('copy');
      el.readOnly = wasReadonly;
    } catch (e) { ok = false; }
  }
  if (btn) {
    if (!btn.dataset.originalText) btn.dataset.originalText = btn.textContent;
    clearTimeout(btn._copyTimer);
    btn.classList.remove('copied', 'copy-error');
    void btn.offsetWidth;
    btn.classList.add(ok ? 'copied' : 'copy-error');
    btn.textContent = ok ? '✓ Скопировано' : 'Не вышло';
    btn._copyTimer = setTimeout(function(){
      btn.classList.remove('copied', 'copy-error');
      btn.textContent = btn.dataset.originalText || 'Скопировать';
    }, 1800);
  }
  if (navigator.vibrate) {
    try { navigator.vibrate(ok ? 12 : [30, 30, 30]); } catch (e) {}
  }
  showToast(ok ? (successMessage || 'Скопировано') : 'Не удалось скопировать. Выделите и скопируйте вручную.', !ok);
}
function togglePassword(id, btn) {
  const el = document.getElementById(id || 'apple-password');
  if (!el) return;
  el.type = el.type === 'password' ? 'text' : 'password';
  if (btn) btn.textContent = el.type === 'password' ? '👁️' : '🙈';
}
function codePanel(accountKey) {
  if (accountKey) {
    const panels = document.querySelectorAll('.code-panel');
    for (const panel of panels) {
      if ((panel.dataset.accountKey || '') === accountKey) return panel;
    }
  }
  return document.querySelector('.code-panel');
}
let wizardCurrent = 0;
function wizardSteps() {
  return Array.from(document.querySelectorAll('#wizard-steps .wizard-step'));
}
function updateWizard() {
  const steps = wizardSteps();
  if (!steps.length) return;
  wizardCurrent = Math.max(0, Math.min(wizardCurrent, steps.length - 1));
  steps.forEach(function(step, index) {
    step.hidden = index !== wizardCurrent;
  });
  const total = steps.length;
  const current = wizardCurrent + 1;
  const counter = document.getElementById('wizard-counter');
  if (counter) counter.textContent = 'Шаг ' + current + ' из ' + total;
  const fill = document.getElementById('wizard-progress-fill');
  if (fill) fill.style.width = ((current / total) * 100).toFixed(2) + '%';
  const track = document.getElementById('wizard-progress-track');
  if (track) {
    track.setAttribute('aria-valuenow', String(current));
    track.setAttribute('aria-valuetext', 'Шаг ' + current + ' из ' + total);
  }
  const homeBtn = document.getElementById('wizard-home');
  const backBtn = document.getElementById('wizard-back');
  if (homeBtn) homeBtn.disabled = wizardCurrent === 0;
  if (backBtn) backBtn.disabled = wizardCurrent === 0;
  const isLast = wizardCurrent === total - 1;
  const nextLabel = document.getElementById('wizard-next-label');
  if (nextLabel) nextLabel.textContent = isLast ? 'Готово' : 'Далее';
  const nextArrow = document.getElementById('wizard-next-arrow');
  const nextCheck = document.getElementById('wizard-next-check');
  if (nextArrow) nextArrow.style.display = isLast ? 'none' : '';
  if (nextCheck) nextCheck.style.display = isLast ? '' : 'none';
}
function scrollToWizard() {
  const card = document.getElementById('wizard-card');
  if (!card) return;
  const reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const top = card.getBoundingClientRect().top + window.scrollY - 76;
  window.scrollTo({ top: Math.max(0, top), behavior: reduce ? 'auto' : 'smooth' });
}
function showWizardStep(index) {
  wizardCurrent = index;
  updateWizard();
  scrollToWizard();
}
function wizardHome() {
  if (wizardCurrent === 0) return;
  showWizardStep(0);
}
function wizardBack() {
  if (wizardCurrent <= 0) return;
  showWizardStep(wizardCurrent - 1);
}
function wizardNext() {
  const steps = wizardSteps();
  if (!steps.length) return;
  if (wizardCurrent >= steps.length - 1) {
    showToast('Инструкция завершена');
    const reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    window.scrollTo({ top: 0, behavior: reduce ? 'auto' : 'smooth' });
    return;
  }
  showWizardStep(wizardCurrent + 1);
}
function stopCodeWaiting(panel) {
  if (!panel) return;
  if (panel._waitTimer) {
    clearInterval(panel._waitTimer);
    panel._waitTimer = null;
  }
  panel.classList.remove('is-waiting');
  panel.removeAttribute('aria-busy');
  const btn = panel.querySelector('.code-request-btn');
  if (btn) btn.disabled = false;
}
function updateCodeTimer(panel) {
  const timer = panel.querySelector('.code-timer');
  if (!timer) return;
  const start = Number(panel.dataset.waitStart || 0);
  if (!start) return;
  const seconds = Math.max(0, Math.floor((Date.now() - start) / 1000));
  timer.textContent = seconds + ' сек';
}
function startCodeWaiting(panel, requestedAt) {
  if (!panel) return;
  if (requestedAt) {
    const parsed = Date.parse(requestedAt);
    if (Number.isFinite(parsed)) panel.dataset.waitStart = String(parsed);
  }
  if (!panel.dataset.waitStart) panel.dataset.waitStart = String(Date.now());
  panel.classList.add('is-waiting');
  panel.setAttribute('aria-busy', 'true');
  const btn = panel.querySelector('.code-request-btn');
  if (btn) btn.disabled = true;
  updateCodeTimer(panel);
  if (!panel._waitTimer) {
    panel._waitTimer = setInterval(function(){ updateCodeTimer(panel); }, 1000);
  }
}
function applyAccountState(state) {
  if (!state || !state.account_key) return;
  const panel = codePanel(state.account_key);
  if (!panel) return;
  const valueEl = panel.querySelector('.code-value');
  const hintEl = panel.querySelector('.code-hint');
  if (state.code) {
    stopCodeWaiting(panel);
    if (valueEl) valueEl.textContent = state.code;
    if (hintEl) hintEl.textContent = 'Введите этот код в окно Apple ID на iPhone. Код действует до ' + (state.expires_at_text || '—') + '.';
    return;
  }
  if (state.status === 'pending') {
    startCodeWaiting(panel, state.requested_at);
    return;
  }
  stopCodeWaiting(panel);
  if (state.status === 'expired') {
    if (valueEl) valueEl.textContent = 'Срок кода истёк';
    if (hintEl) hintEl.textContent = 'Код действовал ограниченное время. Запросите новый.';
  } else if (state.status === 'replaced') {
    if (valueEl) valueEl.textContent = 'Запрос обновлён';
    if (hintEl) hintEl.textContent = 'Для этого Apple ID создан новый запрос кода.';
  }
}
async function requestCode(btn) {
  const panel = btn.closest('.code-panel');
  if (!panel) return;
  const accountKey = panel.dataset.accountKey || '';
  const hint = panel.querySelector('.code-hint');
  if (panel.classList.contains('is-waiting')) return;
  delete panel.dataset.waitStart;
  startCodeWaiting(panel, null);
  try {
    const res = await fetch('/api/orders/' + encodeURIComponent(ORDER_TOKEN) + '/request-code', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ account_key: accountKey })
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      stopCodeWaiting(panel);
      const message = data.message || 'Не удалось отправить запрос';
      if (hint) hint.textContent = message;
      showToast(message, true);
      return;
    }
    startCodeWaiting(panel, data.requested_at || null);
    setTimeout(pollStatus, 900);
  } catch (e) {
    stopCodeWaiting(panel);
    if (hint) hint.textContent = 'Не удалось отправить запрос. Попробуйте ещё раз.';
    showToast('Не удалось отправить запрос', true);
  }
}
async function pollStatus() {
  try {
    const res = await fetch('/api/orders/' + encodeURIComponent(ORDER_TOKEN) + '/status');
    const data = await res.json();
    if (!data.ok) return;
    if (Array.isArray(data.accounts)) {
      data.accounts.forEach(applyAccountState);
    }
  } catch (e) {}
}
function toggleLinkBox() {
  const box = document.getElementById('link-box');
  if (!box) return;
  const isHidden = getComputedStyle(box).display === 'none';
  box.style.display = isHidden ? 'block' : 'none';
  const btn = document.getElementById('other-device-btn');
  if (btn) btn.setAttribute('aria-expanded', isHidden ? 'true' : 'false');
}
function setRating(btn) {
  const row = document.getElementById('rating-row');
  if (!row) return;
  row.querySelectorAll('.chip').forEach(function(x){ x.classList.remove('active'); });
  btn.classList.add('active');
}
function pickSource(btn) {
  const row = document.getElementById('source-row');
  if (!row) return;
  row.querySelectorAll('.chip').forEach(function(x){ x.classList.remove('active'); });
  btn.classList.add('active');
}
function submitReview(btn) {
  btn.textContent = 'Спасибо!';
  btn.disabled = true;
}
updateWizard();
pollStatus();
setInterval(pollStatus, 2500);
</script>"""
    script = script.replace("__ORDER_TOKEN__", json.dumps(token)).replace("__ORDER_URL__", json.dumps(order_url))
    return _page(
        f"Заказ #{order_id}",
        "".join(parts) + script,
        settings,
        content,
        bot_username=bot_username,
    )


def _install_page(
    request: web.Request,
    order,
    item,
    settings: Settings,
    content: Content,
    *,
    bot_username: str = "",
) -> str:
    base = _base_url(request, settings)
    token = str(order["public_token"])
    pid = int(item["product_id"])
    manifest_url = f"{base}/download/{quote(token)}/{pid}/manifest.plist"
    itms = "itms-services://?action=download-manifest&url=" + quote(manifest_url, safe="")
    masked = item["masked_name"] or item["name"]
    version = str(item["version"] or "")
    badge = f"<span class='badge'>v{_e(version)}</span>" if version else ""
    body = (
        '<section class="page-hero"><h1>Установка</h1><div class="hero-art">⬇</div></section>'
        '<div class="card" style="text-align:center;max-width:620px;margin:0 auto 16px">'
        f'<div class="app-icon" style="margin:0 auto 14px;width:76px;height:76px;border-radius:22px;font-size:30px">{_e(_app_icon_letter(item["name"]))}</div>'
        f'<h2 style="font-size:26px;margin:0 0 4px">{_e(item["name"])}</h2>'
        f'<div style="display:flex;justify-content:center;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px">{badge}'
        f'<span class="muted" style="font-size:13px">На телефоне: «{_e(masked)}»</span></div>'
        + (f'<div style="margin:8px 0"><span class="pill-gray">📱 Требуется {_e(item["ios_min"])}</span></div>' if item["ios_min"] else "")
        + f'<div style="margin:18px 0 12px"><a class="btn block" href="{_e(itms)}">📲 Установить на iPhone</a></div>'
        '<div class="notice" style="text-align:left;margin:0 0 14px"><div class="warnbox">⚠️ Установка ещё не завершена. После нажатия «Установить» вернитесь к инструкции — там описаны оставшиеся шаги.</div></div>'
        f'<a class="btn ghost block" href="{base}/payment/return?orderId={quote(token)}">← Вернуться к инструкции</a>'
        '</div>'
    )
    return _page(
        f"{item['name']} — установка", body, settings, content, bot_username=bot_username
    )


def create_app(
    db: Database,
    settings: Settings,
    content: Content,
    *,
    bot=None,
) -> web.Application:
    app = web.Application()
    app["db"] = db
    app["settings"] = settings
    app["content"] = content
    app["bot"] = bot
    app["bot_username"] = getattr(getattr(bot, "me", None), "username", None) if bot is not None else None

    async def _maybe_bot_username() -> str | None:
        username = app.get("bot_username")
        if username:
            return str(username)
        if bot is not None:
            try:
                me = await bot.get_me()
                app["bot_username"] = me.username
                return me.username
            except Exception:
                log.exception("Could not resolve bot username")
        return None

    def _find_order(request: web.Request):
        token = request.query.get("orderId") or request.match_info.get("token") or ""
        return db.get_order_by_public_token(token)

    def _find_item(order, product_id: int):
        order_id = int(order["id"])
        items = db.get_order_items(order_id)
        for item in items:
            if int(item["product_id"]) == int(product_id):
                return item
        return None

    async def health(_: web.Request) -> web.Response:
        return web.json_response({"ok": True, "service": "smartlife-web"})

    async def home(_: web.Request) -> web.Response:
        username = await _maybe_bot_username()
        return web.Response(
            text=_home_page(db, settings, content, bot_username=username or ""),
            content_type="text/html",
        )

    async def prices_page(_: web.Request) -> web.Response:
        username = await _maybe_bot_username()
        return web.Response(
            text=_prices_page(db, settings, content, bot_username=username or ""),
            content_type="text/html",
        )

    async def privacy_page(_: web.Request) -> web.Response:
        username = await _maybe_bot_username()
        text = _legal_page(
            "privacy",
            "Политика конфиденциальности",
            settings,
            content,
            bot_username=username or "",
        )
        if not text:
            return web.Response(status=404, text="Документ не найден", content_type="text/plain")
        return web.Response(text=text, content_type="text/html")

    async def terms_page(_: web.Request) -> web.Response:
        username = await _maybe_bot_username()
        text = _legal_page(
            "terms",
            "Пользовательское соглашение",
            settings,
            content,
            bot_username=username or "",
        )
        if not text:
            return web.Response(status=404, text="Документ не найден", content_type="text/plain")
        return web.Response(text=text, content_type="text/html")

    async def catalog_product(request: web.Request) -> web.Response:
        username = await _maybe_bot_username()
        sku = str(request.match_info.get("sku") or "").strip()
        product = db.get_product_by_sku(sku)
        if not product or not int(product["is_active"] or 0):
            not_found = _page(
                "Приложение не найдено",
                '<div class="card success-card">'
                '<div class="success-icon" style="color:#fbbf24;background:rgba(251,191,36,.1);border-color:rgba(251,191,36,.3)">?</div>'
                "<h2>Приложение не найдено</h2>"
                "<p>Возможно, оно скрыто или удалено из каталога.</p>"
                '<div style="margin-top:16px"><a class="btn" href="/catalog">← В каталог</a></div>'
                "</div>",
                settings,
                content,
                bot_username=username or "",
            )
            return web.Response(status=404, text=not_found, content_type="text/html")
        return web.Response(
            text=_catalog_product_page(
                db, product, settings, content, bot_username=username or ""
            ),
            content_type="text/html",
        )

    async def order_page(request: web.Request) -> web.Response:
        username = await _maybe_bot_username()
        order = _find_order(request)
        if not order:
            return web.Response(
                status=404,
                text=_order_not_found_page(settings, content, bot_username=username or ""),
                content_type="text/html",
            )
        return web.Response(
            text=_order_page(
                request,
                order,
                db.get_order_items(int(order["id"])),
                settings,
                content,
                bot_username=username or "",
            ),
            content_type="text/html",
        )

    async def install_page(request: web.Request) -> web.Response:
        username = await _maybe_bot_username()
        order = _find_order(request)
        if not order or order["status"] != "paid":
            return web.Response(
                status=404,
                text=_order_not_found_page(settings, content, bot_username=username or ""),
                content_type="text/html",
            )
        if _link_expired(order, settings):
            return web.Response(
                status=410,
                text=_page(
                    "Ссылка истекла",
                    '<div class="card success-card"><div class="success-icon" style="color:#fbbf24">⌛</div>'
                    '<h2>Ссылка на установку истекла</h2><p>Напишите в поддержку и укажите номер заказа.</p></div>',
                    settings,
                    content,
                    bot_username=username or "",
                ),
                content_type="text/html",
            )
        try:
            pid = int(request.match_info["product_id"])
        except (KeyError, ValueError):
            raise web.HTTPNotFound()
        item = _find_item(order, pid)
        if not item:
            return web.Response(
                status=404,
                text=_order_not_found_page(settings, content, bot_username=username or ""),
                content_type="text/html",
            )
        return web.Response(
            text=_install_page(
                request, order, item, settings, content, bot_username=username or ""
            ),
            content_type="text/html",
        )

    async def manifest(request: web.Request) -> web.Response:
        order = _find_order(request)
        if not order or order["status"] != "paid" or _link_expired(order, settings):
            raise web.HTTPNotFound()
        try:
            pid = int(request.match_info["product_id"])
        except (KeyError, ValueError):
            raise web.HTTPNotFound()
        item = _find_item(order, pid)
        if not item:
            raise web.HTTPNotFound()
        base = _base_url(request, settings)
        token = quote(str(order["public_token"]))
        title = str(item["name"] or "App")
        bundle = str(item["bundle_id"] or "") or f"com.smartlife.{str(item['sku'] or item['product_id'])}"
        bundle = "".join(ch for ch in bundle if ch.isalnum() or ch in ".-_")
        version = str(item["version"] or "1.0")
        bundle_version = str(item["bundle_version"] or "") or version
        plist = f'''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>items</key>
  <array>
    <dict>
      <key>assets</key>
      <array>
        <dict><key>kind</key><string>software-package</string><key>url</key><string>{xml_escape(base)}/download/{token}/{pid}/app.ipa</string></dict>
        <dict><key>kind</key><string>display-image</string><key>url</key><string>{xml_escape(base)}/download/{token}/{pid}/icon.png</string></dict>
        <dict><key>kind</key><string>full-size-image</string><key>url</key><string>{xml_escape(base)}/download/{token}/{pid}/icon.png</string></dict>
      </array>
      <key>metadata</key>
      <dict>
        <key>bundle-identifier</key><string>{xml_escape(bundle)}</string>
        <key>bundle-version</key><string>{xml_escape(bundle_version)}</string>
        <key>kind</key><string>software</string>
        <key>title</key><string>{xml_escape(title)}</string>
      </dict>
    </dict>
  </array>
</dict>
</plist>
'''
        return web.Response(text=plist, content_type="application/xml")

    async def app_ipa(request: web.Request) -> web.Response:
        order = _find_order(request)
        if not order or order["status"] != "paid" or _link_expired(order, settings):
            raise web.HTTPNotFound()
        try:
            pid = int(request.match_info["product_id"])
        except (KeyError, ValueError):
            raise web.HTTPNotFound()
        item = _find_item(order, pid)
        if not item:
            raise web.HTTPNotFound()
        yandex_path = str(item["yandex_path"] or "").strip()
        if not yandex_path:
            return web.Response(status=404, text="Для приложения не настроен файл IPA")
        if not settings.yandex_disk_public_url:
            return web.Response(status=503, text="Хранилище файлов не настроено")
        try:
            href = await YandexDiskClient(settings.yandex_disk_public_url).get_download_url(yandex_path)
        except YandexDiskError as exc:
            log.warning("Yandex Disk link failed for order #%s: %s", order["id"], exc)
            return web.Response(status=502, text="Не удалось получить ссылку на файл. Попробуйте позже.")
        raise web.HTTPFound(href)

    async def icon(request: web.Request) -> web.Response:
        order = _find_order(request)
        if not order or order["status"] != "paid" or _link_expired(order, settings):
            raise web.HTTPNotFound()
        try:
            pid = int(request.match_info["product_id"])
        except (KeyError, ValueError):
            raise web.HTTPNotFound()
        item = _find_item(order, pid)
        if not item:
            raise web.HTTPNotFound()
        sku = "".join(ch for ch in str(item["sku"] or "").lower() if ch.isalnum() or ch in "-_")
        icons_dir = Path(__file__).resolve().parent / "static" / "app_icons"
        icon_path = icons_dir / f"{sku}.png" if sku else None
        if icon_path and icon_path.is_file():
            body = icon_path.read_bytes()
        elif (icons_dir / "_default.png").is_file():
            body = (icons_dir / "_default.png").read_bytes()
        else:
            body = _ICON_PNG
        return web.Response(body=body, content_type="image/png", headers={"Cache-Control": "public, max-age=3600"})

    async def request_code(request: web.Request) -> web.Response:
        token = request.match_info.get("token", "")
        order = db.get_order_by_public_token(token)
        if not order:
            return web.json_response({"ok": False, "message": "Заказ не найден"}, status=404)
        if order["status"] != "paid":
            return web.json_response({"ok": False, "message": "Заказ ещё не оплачен"}, status=400)
        if _link_expired(order, settings):
            return web.json_response({"ok": False, "message": "Срок ссылки истёк — напишите в поддержку"}, status=410)
        order_id = int(order["id"])
        user_id = int(order["user_id"])
        items = db.get_order_items(order_id)
        groups = group_items_by_apple_account(items, settings)
        if not groups:
            return web.json_response(
                {"ok": False, "message": "В заказе нет приложений для запроса кода"}, status=400
            )
        body: dict = {}
        try:
            if request.can_read_body:
                raw = await request.json()
                if isinstance(raw, dict):
                    body = raw
        except Exception:
            body = {}
        wanted_key = str(body.get("account_key") or "").strip()
        group = None
        if wanted_key:
            group = next((g for g in groups if g.key == wanted_key), None)
            if group is None:
                return web.json_response(
                    {"ok": False, "message": "Этот Apple ID не относится к заказу"}, status=400
                )
        elif len(groups) == 1:
            group = groups[0]
        else:
            return web.json_response(
                {"ok": False, "message": "Укажите Apple ID, для которого нужен код"}, status=400
            )
        req = db.create_code_request(
            order_id,
            user_id,
            apple_account=group.login,
            ttl_minutes=settings.code_ttl_minutes,
        )
        if req is None:
            return web.json_response(
                {"ok": False, "message": "Слишком много запросов по этому заказу. Попробуйте позже или напишите в поддержку."},
                status=429,
            )
        notified = await notify_admins_code_request(bot, db, settings, int(req["id"]))
        expires_text = format_dt(req["expires_at"]) if req["expires_at"] else ""
        message = (
            f"Запрос №{int(req['id'])} отправлен. Код появится здесь, как только его передадут."
            if notified
            else f"Запрос №{int(req['id'])} принят. Код появится здесь, как только его передадут."
        )
        if expires_text:
            message += f" Действует до {expires_text}."
        return web.json_response(
            {
                "ok": True,
                "request_id": int(req["id"]),
                "account_key": group.key,
                "apple_account": group.login,
                "requested_at": req["created_at"] or "",
                "expires_at": req["expires_at"] or "",
                "expires_at_text": expires_text,
                "message": message,
            }
        )

    async def order_status(request: web.Request) -> web.Response:
        token = request.match_info.get("token", "")
        order = db.get_order_by_public_token(token)
        if not order:
            return web.json_response({"ok": False}, status=404)
        order_id = int(order["id"])
        items = db.get_order_items(order_id)
        groups = group_items_by_apple_account(items, settings)
        accounts = []
        for group in groups:
            row = db.get_latest_code_request(order_id, group.login)
            state = public_code_state(row)
            state["account_key"] = group.key
            state["apple_account"] = group.login
            accounts.append(state)
        primary = accounts[0] if accounts else public_code_state(None)
        return web.json_response(
            {
                "ok": True,
                "paid": order["status"] == "paid",
                "accounts": accounts,
                "code": primary.get("code", ""),
                "requested_at": primary.get("requested_at", ""),
                "requested_at_text": primary.get("requested_at_text", ""),
                "code_sent_at": primary.get("sent_at", ""),
                "expired": _link_expired(order, settings),
            }
        )

    async def order_qr(request: web.Request) -> web.Response:
        token = request.match_info.get("token", "")
        order = db.get_order_by_public_token(token)
        if not order or order["status"] != "paid":
            raise web.HTTPNotFound()
        base = _base_url(request, settings)
        url = f"{base}/payment/return?orderId={quote(str(order['public_token']))}"
        return web.Response(
            text=_qr_svg(url),
            content_type="image/svg+xml",
            headers={"Cache-Control": "no-store"},
        )

    async def platega_callback(request: web.Request) -> web.Response:
        if not settings.platega_configured:
            return web.json_response(
                {"ok": False, "message": "Platega не настроена"}, status=404
            )
        merchant = request.headers.get("X-MerchantId", "")
        secret = request.headers.get("X-Secret", "")
        if not (
            hmac.compare_digest(merchant, settings.platega_merchant_id)
            and hmac.compare_digest(secret, settings.platega_secret)
        ):
            log.warning("Platega callback rejected: invalid credentials")
            return web.json_response({"ok": False}, status=401)
        try:
            data = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "message": "Некорректный JSON"}, status=400
            )
        if not isinstance(data, dict):
            return web.json_response({"ok": False}, status=400)
        tx_id = str(data.get("id") or "").strip()
        status = str(data.get("status") or "").upper()
        if not tx_id:
            return web.json_response(
                {"ok": False, "message": "Не указан id платежа"}, status=400
            )
        order = db.get_order_by_payment_id(tx_id)
        if not order:
            payload = str(data.get("payload") or "")
            if payload.startswith("order:"):
                try:
                    candidate = db.get_order(int(payload.split(":", 1)[1]))
                except (TypeError, ValueError):
                    candidate = None
                if candidate and str(candidate["payment_id"] or "") == tx_id:
                    order = candidate
        if not order:
            log.warning("Platega callback for unknown transaction %s", tx_id)
            return web.json_response({"ok": True, "ignored": "unknown_transaction"})
        try:
            amount_ok = data.get("amount") is not None and abs(
                float(data["amount"]) - float(order["total"])
            ) < 0.01
        except (TypeError, ValueError):
            amount_ok = False
        currency = str(data.get("currency") or "RUB").upper()
        if currency != "RUB" or not amount_ok:
            log.warning(
                "Platega callback mismatch for order #%s: amount=%s currency=%s",
                order["id"],
                data.get("amount"),
                currency,
            )
            return web.json_response(
                {"ok": False, "message": "Сумма или валюта не совпадают"}, status=400
            )
        order_id = int(order["id"])
        if status == "CONFIRMED":
            if order["status"] == "paid":
                return web.json_response({"ok": True})
            if bot is not None:
                await activate_order(
                    bot,
                    db,
                    settings,
                    content,
                    order_id,
                    payment_id=tx_id,
                    allow_canceled=True,
                )
            else:
                db.mark_order_paid(
                    order_id,
                    settings.support_days,
                    tx_id,
                    allow_canceled=True,
                )
            log.info("Platega confirmed order #%s", order_id)
            return web.json_response({"ok": True})
        if status == "CANCELED":
            if order["status"] == "pending":
                db.cancel_order(order_id)
                log.info("Platega canceled order #%s", order_id)
            return web.json_response({"ok": True})
        if status in ("CHARGEBACKED", "PARTIALLY_REFUNDED", "DISPUTED"):
            log.warning(
                "Platega status %s for order #%s (tx %s)",
                status,
                order_id,
                tx_id,
            )
        return web.json_response({"ok": True})

    async def guides(_: web.Request) -> web.Response:
        username = await _maybe_bot_username()
        body = (
            '<section class="page-hero"><h1>Инструкции</h1><div class="hero-art">📘</div></section>'
            '<div class="card">'
            '<div class="section-title">Как установить приложение</div>'
            '<div class="step-block"><div class="step-head"><div class="step-num">1</div>'
            '<div><h3>Выключите VPN на iPhone</h3><p>Настройки → VPN → выкл. На время установки VPN лучше отключить.</p></div></div></div>'
            '<div class="step-block"><div class="step-head"><div class="step-num">2</div>'
            '<div><h3>Откройте персональную ссылку в Safari</h3><p>Не во встроенном браузере Telegram — установка запускается только из Safari.</p></div></div></div>'
            '<div class="step-block"><div class="step-head"><div class="step-num">3</div>'
            '<div><h3>Нажмите «Установить на iPhone»</h3><p>Подтвердите установку и дождитесь появления приложения на экране «Домой».</p></div></div></div>'
            '<div class="step-block"><div class="step-head"><div class="step-num">4</div>'
            '<div><h3>Войдите в выданный Apple ID</h3><p>Настройки → ваше имя → «Контент и покупки» → «Выйти» → «Не Ваше имя?» → войдите в выданный аккаунт. iCloud не отключайте.</p></div></div></div>'
            '<div class="step-block"><div class="step-head"><div class="step-num">5</div>'
            '<div><h3>Запросите код подтверждения</h3><p>Если App Store попросит код, нажмите на странице заказа «Я отправил(-а) код» и введите код, который появится на странице.</p></div></div></div>'
            '<div class="step-block"><div class="step-head"><div class="step-num">6</div>'
            '<div><h3>Вернитесь в свой аккаунт</h3><p>«Контент и покупки» → «Выйти» → снова «Контент и покупки» → «Продолжить».</p></div></div></div>'
            '</div>'
        )
        return web.Response(
            text=_page("Инструкция", body, settings, content, bot_username=username or ""),
            content_type="text/html",
        )

    static_dir = Path(__file__).resolve().parent / "static"
    if static_dir.is_dir():
        app.router.add_static("/static", static_dir)
    app.router.add_get("/", home)
    app.router.add_get("/catalog", home)
    app.router.add_get("/catalog/{sku}", catalog_product)
    app.router.add_get("/prices", prices_page)
    app.router.add_get("/privacy", privacy_page)
    app.router.add_get("/terms", terms_page)
    app.router.add_get("/guides", guides)
    app.router.add_get("/healthz", health)
    app.router.add_get("/payment/return", order_page)
    app.router.add_get("/download/{token}/{product_id}", install_page)
    app.router.add_get("/download/{token}/{product_id}/manifest.plist", manifest)
    app.router.add_get("/download/{token}/{product_id}/app.ipa", app_ipa)
    app.router.add_get("/download/{token}/{product_id}/icon.png", icon)
    app.router.add_post("/api/orders/{token}/request-code", request_code)
    app.router.add_get("/api/orders/{token}/status", order_status)
    app.router.add_get("/api/orders/{token}/qr.svg", order_qr)
    app.router.add_post("/api/payments/platega/callback", platega_callback)
    return app


async def start_web_server(app: web.Application, host: str, port: int) -> web.AppRunner:
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    log.info("Web server started on http://%s:%s", host, port)
    return runner
