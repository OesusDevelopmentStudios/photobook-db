// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

// The settings' search field. Without this script the field stays hidden and the page works as before.
// While a search is typed, the sidebar shows each section with matches, followed by its matching settings;
// Enter opens the first one.

"use strict";

(function () {
    const field = document.querySelector(".settings-search");
    const sidebar = document.querySelector(".settings-sidebar");
    const results = document.querySelector(".settings-results");
    const index = document.querySelector(".settings-index");
    if (!field || !sidebar || !results || !index) {
        return;
    }

    // Every typed word must be in the setting's label, one of its keywords or its section's name, in any case.
    const settings = Array.from(index.querySelectorAll("a"), (link) => ({
        href: link.getAttribute("href"),
        label: link.textContent.trim(),
        section: link.dataset.section,
        words: [link.textContent, link.dataset.keywords, link.dataset.section].join(" ").toLowerCase(),
    }));

    function matches(query) {
        const typed = query.toLowerCase().split(/\s+/).filter((word) => word !== "");
        return settings.filter((setting) => typed.every((word) => setting.words.includes(word)));
    }

    function link(href, text, className) {
        const element = document.createElement("a");
        element.href = href;
        element.textContent = text;  // never markup: the labels come from the page, but stay text
        element.className = className;
        element.setAttribute("role", "listitem");
        return element;
    }

    function show(query) {
        const searching = query.trim() !== "";
        sidebar.hidden = searching;
        results.hidden = !searching;
        results.replaceChildren();
        if (!searching) {
            return;
        }

        const found = matches(query);
        if (found.length === 0) {
            const nothing = document.createElement("p");
            nothing.className = "hint";
            nothing.textContent = "No setting matches.";
            results.append(nothing);
            return;
        }

        let section = null;
        for (const setting of found) {  // the index is in the sidebar's order, so each section comes once
            if (setting.section !== section) {
                section = setting.section;
                results.append(link(setting.href.split("#")[0], section, "result-section"));
            }

            results.append(link(setting.href, setting.label, "result-setting"));
        }
    }

    field.addEventListener("input", () => show(field.value));
    field.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
            const first = results.querySelector(".result-setting");
            if (first) {
                event.preventDefault();
                window.location.href = first.href;
            }
        } else if (event.key === "Escape" && field.value !== "") {
            event.preventDefault();
            field.value = "";
            show("");
        }
    });

    field.hidden = false;
})();
