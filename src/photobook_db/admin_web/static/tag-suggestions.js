// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

// Suggests tags of the namespace chosen beside a tag field, as they are typed. Without this script the field suggests
// the most used tags of the namespace the page came with.

"use strict";

(function () {
    const TYPING_PAUSE_MS = 150;
    const picker = document.querySelector("select[data-suggests]");
    const field = document.getElementById(picker.dataset.suggests);
    const list = field.list;
    let timer = null;
    let asked = 0;

    async function suggest() {
        const number = ++asked;
        const path = `/admin/namespaces/${encodeURIComponent(picker.value)}/suggestions`;
        try {
            const response = await fetch(`${path}?${new URLSearchParams({ typed: field.value })}`);
            const names = response.ok ? await response.json() : [];
            if (number === asked) {  // an older answer may come later
                list.replaceChildren(...names.map((name) => new Option(name, name)));
            }
        } catch {
            // Without an answer, typing goes on as before.
        }
    }

    field.addEventListener("input", () => {
        clearTimeout(timer);
        timer = setTimeout(suggest, TYPING_PAUSE_MS);
    });
    picker.addEventListener("change", () => {
        field.focus();
        suggest();
    });
})();
