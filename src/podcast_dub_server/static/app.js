// 確認ダイアログ、断られた操作の理由の表示、言語の切り替え、URL のコピー、プレーヤー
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

function play({ play: src, title, episode }) {
  player.hidden = false;
  document.getElementById("player-title").textContent = title;
  if (audio.getAttribute("src") !== src) audio.src = src;
  audio.play().catch((e) => {
    if (e.name !== "AbortError") alert(`再生できません: ${e.message}`);
  });
  htmx.ajax("POST", `/episodes/${episode}/seen`, { source: player, swap: "none" });
  if ("mediaSession" in navigator) {
    navigator.mediaSession.metadata = new MediaMetadata({ title });
    navigator.mediaSession.setActionHandler("seekbackward", () => skip(-15));
    navigator.mediaSession.setActionHandler("seekforward", () => skip(30));
  }
}

// ---- URL のコピー ----

function copy(button) {
  // navigator.clipboard は HTTPS でしか使えない
  const input = button.parentElement.querySelector("input");
  input.select();
  button.textContent = document.execCommand("copy") ? "コピーしました" : "長押しでコピーしてください";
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
