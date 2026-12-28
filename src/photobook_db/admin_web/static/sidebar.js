// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

// Collapses the sidebar to its icons and back. A cookie keeps the choice, so the server sends the next page that way.

"use strict";

(function () {
    const button = document.querySelector(".sidebar button.collapse");
    const label = button.querySelector("span");
    const links = document.querySelectorAll(".sidebar-menu a:not(.update-notice)");

    function show(collapsed) {
        document.body.classList.toggle("collapsed", collapsed);
        button.setAttribute("aria-expanded", String(!collapsed));
        label.textContent = collapsed ? "Expand" : "Collapse";
        for (const named of [button, ...links]) {
            named.title = collapsed ? named.textContent.trim() : "";
        }
    }

    button.addEventListener("click", () => {
        const collapsed = !document.body.classList.contains("collapsed");
        const choice = collapsed ? "collapsed" : "open";
        document.cookie = `photobook_sidebar=${choice}; path=/admin; max-age=31536000; samesite=strict`;  // a year
        show(collapsed);
    });

    show(document.body.classList.contains("collapsed"));
    button.hidden = false;
})();
