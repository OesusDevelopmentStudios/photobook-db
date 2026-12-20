// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

// The tagging pages' script; without it they show the same, as it was when they loaded.
// - The category list shows the chosen category at once, instead of with its Show button.
// - The parts the tagger changes stay up to date: every few seconds the server renders them again (the script tag's
//   data-progress-url), and each one marked data-live takes the place of the element with its id. The forms are never
//   touched, so nothing typed is lost. Where This computer is the only such part (Settings → Tagging), the updates end
//   once its check is done.
// - When the check of the computer ends with Not possible, the page is loaded again from its address (data-page-url),
//   not reloaded: it may be the answer to a form, which the browser would offer to send again.

"use strict";

(function () {
    const PERIOD_MS = 5000;
    const progressUrl = document.currentScript?.dataset.progressUrl;
    const pageUrl = document.currentScript?.dataset.pageUrl;
    let timer = null; // null while a request is under way, and after stopping

    const picker = document.querySelector(".category-picker");
    if (picker) {
        picker.querySelector("button").remove();
        picker.querySelector("select").addEventListener("change", () => picker.submit());
    }

    if (!progressUrl || !pageUrl || !document.querySelector("[data-live]")) {
        return;
    }

    function schedule() {
        timer = setTimeout(refresh, PERIOD_MS);
    }

    async function refresh() {
        timer = null;
        if (document.hidden) {
            schedule();
            return;
        }

        let response;
        try {
            // A redirect means the login has ended: stop rather than show the login page's parts.
            response = await fetch(progressUrl, { redirect: "manual", cache: "no-store" });
        } catch {
            return; // the server is away; reloading the page starts again
        }

        if (!response.ok) {
            return;
        }

        const fresh = new DOMParser().parseFromString(await response.text(), "text/html");
        const computer = fresh.getElementById("live-computer");
        if (computer?.dataset.suitability === "not_possible") {
            window.location.replace(pageUrl); // which then shows only the reason
            return;
        }

        for (const part of fresh.querySelectorAll("[data-live][id]")) {
            const current = document.getElementById(part.id);
            if (current && current.outerHTML !== part.outerHTML) {
                current.replaceWith(document.importNode(part, true));
            }
        }

        const parts = document.querySelectorAll("[data-live]");
        if (parts.length === 1 && parts[0].id === "live-computer" && computer?.dataset.suitability !== "checking") {
            return;  // nothing changes there any more
        }
        schedule();
    }

    // Back to a hidden tab: at once, not at the end of the wait.
    document.addEventListener("visibilitychange", () => {
        if (!document.hidden && timer !== null) {
            clearTimeout(timer);
            refresh();
        }
    });

    schedule();
})();
