// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

// Dragging a rating by its handle to another place. The other rows make room as it goes; dropped, the new order is sent
// as the arrow buttons send theirs. Escape puts it back.

"use strict";

(function () {
    const rows = document.querySelector(".ratings tbody");
    let dragged = null;
    let before = [];  // the order as it was
    let dropped = false;  // not after Escape; browsers disagree on what dragend says about it

    for (const handle of rows.querySelectorAll(".handle")) {
        handle.draggable = true;
        handle.addEventListener("dragstart", (event) => {
            dragged = handle.closest("tr");
            before = [...rows.children];
            dropped = false;
            event.dataTransfer.effectAllowed = "move";
            event.dataTransfer.setData("text/plain", "");  // Firefox drags nothing without data
            event.dataTransfer.setDragImage(dragged, 0, dragged.offsetHeight / 2);
            setTimeout(() => dragged?.classList.add("dragged"));  // after its picture is taken
        });
        handle.addEventListener("dragend", () => {
            dragged.classList.remove("dragged");
            dragged = null;
            if (!dropped) {
                rows.replaceChildren(...before);
            } else if (before.some((row, place) => row !== rows.children[place])) {
                document.getElementById("order").submit();
            }
        });
    }

    // The place whose middle the pointer has passed; the whole page takes the drop, so that it need not be exact.
    function follow(event) {
        if (!dragged) {
            return;
        }

        event.preventDefault();
        event.dataTransfer.dropEffect = "move";
        const next = [...rows.children].find((row) => {
            const box = row.getBoundingClientRect();
            return row !== dragged && event.clientY < box.top + box.height / 2;
        });
        if (dragged.nextElementSibling !== (next ?? null)) {
            rows.insertBefore(dragged, next ?? null);
        }
    }

    document.addEventListener("dragover", follow);
    document.addEventListener("dragenter", follow);  // also at once over a row that has just moved there
    document.addEventListener("drop", (event) => {
        if (dragged) {
            event.preventDefault();
            dropped = true;
        }
    });
})();
