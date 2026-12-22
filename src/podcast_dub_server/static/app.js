// 確認ダイアログの開け閉め、断られた操作の理由の表示、表示する言語の切り替えだけを行う
const dialog = document.getElementById("dialog");

document.addEventListener("htmx:afterSwap", (e) => {
  if (e.detail.target === dialog) dialog.showModal();
});

document.addEventListener("htmx:afterRequest", (e) => {
  if (dialog.contains(e.detail.elt)) dialog.close();
});

document.addEventListener("htmx:responseError", (e) => alert(e.detail.xhr.responseText));

// タイトルと説明の、日本語と英語の切り替え
document.addEventListener("click", (e) => {
  const info = e.target.closest(".info[data-lang] button.lang:not([hx-post])")?.closest(".info");
  if (info) info.dataset.lang = info.dataset.lang === "ja" ? "en" : "ja";
});
