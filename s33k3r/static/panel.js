// The Live page's chart on its own, for the v2 dashboard: "/?panel=chart" shows only the chart card, drawn by the same
// app.js and desk.js. Without that in the address this file does nothing. Display only.
"use strict";
(() => {
  if (new URLSearchParams(location.search).get("panel") !== "chart") return;
  const css = document.createElement("style");
  css.textContent = `html,body{background:transparent!important;overflow:hidden}
    body::before,body::after{display:none!important}
    body>:not(#panel):not(#toasts){display:none!important}
    #panel{display:flex;flex-direction:column;gap:8px}#panel .card{margin:0;animation:none}`;
  document.head.append(css);
  document.addEventListener("DOMContentLoaded", () => {              // app.js and desk.js have already run by now
    const box = document.createElement("div"), card = document.querySelector(".chartcard");
    box.id = "panel"; box.append($("staleBar"), card); document.body.append(box);
    alertsOn = false;                                                // the recorder's own page does the beeping
    const more = card.querySelector('a[href="#charts"]'); if (more){ more.href = "/#charts"; more.target = "_blank"; more.rel = "noopener"; }
    // tell the page around it how tall to be, once there is something to show
    const tell = () => { if (S && window.parent !== window) window.parent.postMessage({s33k3rChart: Math.ceil(box.getBoundingClientRect().height), coin: S.coin}, "*"); };
    new ResizeObserver(tell).observe(box); setInterval(tell, 1000);
  });
})();
