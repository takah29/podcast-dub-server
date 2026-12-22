// 今いるページの印、メニュー、確認ダイアログ、断られた操作の理由の表示、言語の切り替え、URL のコピー、プレーヤー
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
    const here = path === "/" ? location.pathname === "/" : location.pathname.startsWith(path);
    if (here) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
}
markPage();
document.addEventListener("htmx:afterSettle", markPage);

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

function setSpeed(value) {
  // 音声を替えると playbackRate は defaultPlaybackRate に戻る
  audio.defaultPlaybackRate = audio.playbackRate = Number(value);
}

if ([...speed.options].some((o) => o.value === localStorage.speed)) speed.value = localStorage.speed;
setSpeed(speed.value);
speed.addEventListener("change", () => {
  localStorage.speed = speed.value;
  setSpeed(speed.value);
});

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

function play({ play: src, title, episode, image }) {
  player.hidden = false;
  showArt(image);
  document.getElementById("player-title").textContent = title;
  if (audio.getAttribute("src") !== src) audio.src = src;
  start();
  htmx.ajax("POST", `/episodes/${episode}/seen`, { source: player, swap: "none" });
  if ("mediaSession" in navigator) {
    navigator.mediaSession.metadata = new MediaMetadata({ title, artwork: image ? [{ src: image }] : [] });
    navigator.mediaSession.setActionHandler("seekbackward", () => skip(-15));
    navigator.mediaSession.setActionHandler("seekforward", () => skip(30));
  }
}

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
