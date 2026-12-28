// 画面の動きのうち、HTMX だけではできないもの
const dialog = document.getElementById("dialog");

document.addEventListener("htmx:afterSwap", (e) => {
  if (e.detail.target === dialog) dialog.showModal();
});

document.addEventListener("htmx:afterRequest", (e) => {
  if (dialog.contains(e.detail.elt)) dialog.close();
});

document.addEventListener("htmx:responseError", (e) => alert(e.detail.xhr.responseText));
document.addEventListener("htmx:sendError", (e) => {
  // 自動の問い合わせでは出さない
  if (e.detail.requestConfig.triggeringEvent?.type === "click") alert("サーバーにつながりません");
});

// ヘッダーはページを移動しても差し替わらないので、今いるページの印はここで付け直す
function markPage() {
  for (const a of document.querySelectorAll("nav a")) {
    const path = a.getAttribute("href");
    const page = location.pathname.replace(/^\/episodes\/.*/, "/done"); // 対訳は、変換済みの回のページ
    const here = path === "/" ? page === "/" : page.startsWith(path);
    if (here) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
}
markPage();
document.addEventListener("htmx:afterSettle", markPage);

// 変換の経過時間
function showElapsed() {
  for (const el of document.querySelectorAll("[data-since]")) {
    const s = Math.max(Math.floor(Date.now() / 1000 - el.dataset.since), 0);
    const [h, m] = [Math.floor(s / 3600), Math.floor(s / 60) % 60];
    const two = (n) => String(n).padStart(2, "0");
    el.textContent = `経過 ${h ? `${h}:${two(m)}` : m}:${two(s % 60)}`;
  }
}
showElapsed();
setInterval(showElapsed, 1000);
document.addEventListener("htmx:afterSettle", showElapsed);

// 開いたメニューは、外側か中のボタンを押すと閉じる
document.addEventListener("click", (e) => {
  for (const menu of document.querySelectorAll(".menu[open]")) {
    if (!e.target.closest("summary") || !menu.contains(e.target)) menu.open = false;
  }
});

// 見出しのチェックで、出ている回をまとめて選ぶ
document.addEventListener("change", (e) => {
  if (e.target.id !== "select-all") return;
  for (const box of document.querySelectorAll('[name="ids"]')) box.checked = e.target.checked;
});

// ---- プレーヤー。ページの移動で差し替わらない所にあるので、再生が続く ----

const player = document.getElementById("player");
const audio = document.getElementById("audio");
const speed = document.getElementById("speed");
const speedButtons = document.querySelectorAll("[data-speed]");

// 0.5〜2.0 倍を、0.1 刻みで
function setSpeed(value) {
  const rate = Math.round(Math.min(Math.max(value, 0.5), 2) * 10) / 10;
  // 音声を替えると playbackRate は defaultPlaybackRate に戻る
  audio.defaultPlaybackRate = audio.playbackRate = localStorage.speed = rate;
  speed.textContent = `${rate.toFixed(1)} 倍`;
  for (const b of speedButtons) b.disabled = rate === (b.dataset.speed < 0 ? 0.5 : 2);
}

setSpeed(Number(localStorage.speed) || 1);
for (const b of speedButtons) {
  b.addEventListener("click", () => setSpeed(audio.playbackRate + Number(b.dataset.speed)));
}

const skip = (seconds) => { audio.currentTime = Math.max(0, audio.currentTime + seconds); };

const seek = document.getElementById("seek");
const volume = document.getElementById("volume");
let seeking = false;

function clock(seconds) {
  if (!Number.isFinite(seconds)) return "-:--";
  const s = Math.floor(seconds);
  const [h, m] = [Math.floor(s / 3600), Math.floor(s / 60) % 60];
  const tail = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${tail}` : `${m}:${tail}`;
}

function fill(range) {
  range.style.setProperty("--done", `${(range.value / (range.max || 1)) * 100 || 0}%`);
}

function showTime() {
  seek.max = Number.isFinite(audio.duration) ? audio.duration : 0;
  if (!seeking) seek.value = audio.currentTime;
  document.getElementById("now").textContent = clock(Number(seek.value));
  document.getElementById("length").textContent = clock(audio.duration);
  fill(seek);
}

for (const name of ["timeupdate", "durationchange", "emptied", "seeked"]) audio.addEventListener(name, showTime);
for (const name of ["play", "pause", "emptied"]) {
  audio.addEventListener(name, () => player.classList.toggle("playing", !audio.paused));
}
// 動かしている間は表示だけを変え、離したところへ移る
seek.addEventListener("input", () => { seeking = true; showTime(); });
seek.addEventListener("change", () => { seeking = false; audio.currentTime = Number(seek.value); });

function setVolume() {
  audio.volume = Number(volume.value);
  fill(volume);
}
volume.value = localStorage.volume ?? 1;
setVolume();
volume.addEventListener("input", () => { localStorage.volume = volume.value; setVolume(); });

const start = () => audio.play().catch((e) => {
  if (e.name !== "AbortError") alert(`再生できません: ${e.message}`);
});
document.getElementById("toggle").addEventListener("click", () => (audio.paused ? start() : audio.pause()));

function showArt(url) {
  const art = player.querySelector(".art");
  art.querySelector("img")?.remove();
  if (!url) return;
  const img = document.createElement("img");
  Object.assign(img, { alt: "", referrerPolicy: "no-referrer", src: url });
  art.append(img);
}

// 聴いた位置を、音声ごとにこのブラウザに覚えておき、次は続きから始める
const KEPT = 200; // 覚えておく音声の数
let savedAt = 0;

function positions() {
  try { return JSON.parse(localStorage.positions ?? "{}"); } catch { return {}; }
}

function savePosition() {
  const src = audio.getAttribute("src");
  // 読み込みや移動の途中は、位置がまだ決まっていない
  if (!src || audio.readyState < 2 || audio.seeking) return;
  savedAt = Date.now();
  const kept = positions();
  delete kept[src]; // 入れ直して、新しいものを後ろに並べる
  // 最後まで聴いたものは、次は初めから
  if (!audio.ended && !(audio.duration - audio.currentTime < 15)) kept[src] = Math.floor(audio.currentTime);
  localStorage.positions = JSON.stringify(Object.fromEntries(Object.entries(kept).slice(-KEPT)));
}

audio.addEventListener("timeupdate", () => {
  if (!audio.paused && Date.now() - savedAt > 5000) savePosition();
});
for (const name of ["pause", "seeked", "ended"]) audio.addEventListener(name, savePosition);
addEventListener("pagehide", savePosition);

// 対訳があるのは日本語版だけ。原音のときは、ただの表示に戻す
const track = player.querySelector(".track");

function linkTranscript(url) {
  if (url) track.href = url;
  else track.removeAttribute("href");
  htmx.process(track); // htmx は、付けたときの行き先を覚えている
}

function play({ play: src, title, episode, image, at }) {
  player.hidden = false;
  showArt(image);
  document.getElementById("player-title").textContent = title;
  linkTranscript(src.startsWith("/media/") ? `/episodes/${episode}/transcript` : null);
  if (audio.getAttribute("src") !== src) {
    savePosition();
    audio.src = src;
    at ??= positions()[src];
  }
  if (at !== undefined) audio.currentTime = Number(at);
  start();
  htmx.ajax("POST", `/episodes/${episode}/seen`, { source: player, swap: "none" });
  if ("mediaSession" in navigator) {
    navigator.mediaSession.metadata = new MediaMetadata({ title, artwork: image ? [{ src: image }] : [] });
    navigator.mediaSession.setActionHandler("seekbackward", () => skip(-15));
    navigator.mediaSession.setActionHandler("seekforward", () => skip(30));
  }
}

// ---- 対訳。行を押すとそこから再生し、再生中の行に印を付ける ----

document.addEventListener("click", (e) => {
  const line = e.target.closest(".transcript [data-at], .chapter");
  // 文字を選択しているときは、再生しない
  if (!line || (!e.target.closest("button") && String(getSelection()))) return;
  play({ ...document.querySelector(".transcript").dataset, at: line.dataset.at });
});

// 目次は、先頭の 10 個だけを出しておく
document.addEventListener("click", (e) => {
  const more = e.target.closest(".more");
  if (!more) return;
  const all = more.parentElement.classList.toggle("all");
  more.textContent = all ? more.dataset.less : more.dataset.all;
});

function markLine() {
  const list = document.querySelector(".transcript");
  if (!list) return;
  const playing = audio.getAttribute("src") === list.dataset.play;
  let now = null;
  for (const line of list.querySelectorAll("[data-at]")) {
    if (playing && Number(line.dataset.at) <= audio.currentTime + 0.05) now = line;
  }
  if (now?.hasAttribute("aria-current")) return;
  list.querySelector("[aria-current]")?.removeAttribute("aria-current");
  now?.setAttribute("aria-current", "true");
}
for (const name of ["timeupdate", "seeked", "emptied"]) audio.addEventListener(name, markLine);
document.addEventListener("htmx:afterSettle", markLine);

// プレーヤーから対訳を開いたら、再生中の行まで送る
let toLine = false;

function showLine() {
  document.querySelector(".transcript [aria-current]")?.scrollIntoView();
}

document.addEventListener("click", (e) => {
  if (!e.target.closest(".track[href]") || e.ctrlKey || e.metaKey || e.shiftKey) return;
  toLine = document.querySelector(".transcript")?.dataset.play !== audio.getAttribute("src");
  if (toLine) return;
  // もう開いているので、読み込み直さない
  e.preventDefault();
  e.stopPropagation();
  showLine();
}, true);

document.addEventListener("htmx:afterSettle", () => {
  if (!toLine || !document.querySelector(".transcript")) return;
  toLine = false;
  setTimeout(showLine); // htmx がページの先頭へ戻した後
});

// ---- URL のコピー ----

function copy(button) {
  // navigator.clipboard は HTTPS でしか使えない
  const input = button.parentElement.querySelector("input");
  input.select();
  button.querySelector("span").textContent = document.execCommand("copy") ? "コピーしました" : "長押しでコピーしてください";
}

document.addEventListener("click", (e) => {
  const button = e.target.closest("button");
  if (!button) return;
  if (button.dataset.play) play(button.dataset);
  else if (button.dataset.skip) skip(Number(button.dataset.skip));
  else if ("copy" in button.dataset) copy(button);
  else if (button.matches(".lang:not([hx-post])")) {
    const info = button.closest(".info");
    info.dataset.lang = info.dataset.lang === "ja" ? "en" : "ja";
  }
});
