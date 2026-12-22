// 確認ダイアログの開け閉めと、断られた操作の理由の表示だけを行う
const dialog = document.getElementById("dialog");

document.addEventListener("htmx:afterSwap", (e) => {
  if (e.detail.target === dialog) dialog.showModal();
});

document.addEventListener("htmx:afterRequest", (e) => {
  if (dialog.contains(e.detail.elt)) dialog.close();
});

document.addEventListener("htmx:responseError", (e) => alert(e.detail.xhr.responseText));
