// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

// Keeps the parts of the Auto Tagging page that the tagger changes up to date: every few seconds the server renders
// them again, and each one marked data-live takes the place of the element with its id. The forms are never touched,
// so nothing typed is lost. Without this script the page shows them as they were when it loaded.

"use strict";

(function () {
    const PERIOD_MS = 5000;
    const PROGRESS_URL = "/admin/auto-tagging/progress";
    let timer = null; // null while a request is under way, and after stopping

    if (!document.querySelector("[data-live]")) {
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
            response = await fetch(PROGRESS_URL, { redirect: "manual", cache: "no-store" });
        } catch {
            return; // the server is away; reloading the page starts again
        }

        if (!response.ok) {
            return;
        }

        const fresh = new DOMParser().parseFromString(await response.text(), "text/html");
        const computer = fresh.getElementById("live-computer");
        if (computer?.dataset.suitability === "not_possible") {
            window.location.reload(); // the page then shows only the reason
            return;
        }

        for (const part of fresh.querySelectorAll("[data-live][id]")) {
            const current = document.getElementById(part.id);
            if (current && current.outerHTML !== part.outerHTML) {
                current.replaceWith(document.importNode(part, true));
            }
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
