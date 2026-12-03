import { Component, useState, useEffect } from "@odoo/owl";
import { usePos } from "@point_of_sale/app/hooks/pos_hook";
import { useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";
import { ProductScreen } from "@point_of_sale/app/screens/product_screen/product_screen";
import { Dialog } from "@web/core/dialog/dialog";

const CASH_CUSTOMER_NAME = "CASH CUSTOMER";
const MIN_CHARS = 3;

// ─────────────────────────────────────────────
//  Create Customer Dialog
// ─────────────────────────────────────────────
export class CreateCustomerDialog extends Component {
    static template = "pos_cash_customer_contact.CreateCustomerDialog";
    static components = { Dialog };
    static props = {
        phone: { type: String, default: "" },
        autoTag: { type: Object, default: null },
        onCreated: Function,
        close: Function,
    };

    setup() {
        console.log("🔵 CreateCustomerDialog setup() called");
        this.orm = useService("orm");
        this.notification = useService("notification");

        const query = this.props.phone || "";
        const digitsOnly = query.replace(/\D/g, "");
        const isPhone = /^\d+$/.test(digitsOnly) && digitsOnly.length >= 3;

        this.form = useState({
            name: query,
            phone: isPhone ? query : "",
            email: "",
            gender: "",
            saving: false,
            error: "",
            tagId: this.props.autoTag ? this.props.autoTag.id : false,
            tagName: this.props.autoTag ? this.props.autoTag.name : "",
        });

        console.log("🔵 CreateCustomerDialog form initialized:", this.form);

        // Set up keyboard shortcut listener for Alt+C
        useEffect(() => {
            console.log("🟢 useEffect hook - Setting up keyboard listener");

            // IMPORTANT: Use capture phase (true) to ensure we catch the event before other handlers
            const handleKeyDown = (event) => {
                console.log("⌨️ Raw Key Event:", {
                    key: event.key,
                    code: event.code,
                    altKey: event.altKey,
                    ctrlKey: event.ctrlKey,
                    shiftKey: event.shiftKey,
                    metaKey: event.metaKey,
                });

                // Check for Alt+C combination (case insensitive)
                if (event.altKey && (event.key === 'c' || event.key === 'C')) {
                    console.log("✅ Alt+C detected! Preventing default and calling onSave()");
                    event.preventDefault();
                    event.stopPropagation();
                    this.onSave();
                }
                // Also try Ctrl+S as backup (common save shortcut)
                else if ((event.ctrlKey || event.metaKey) && (event.key === 's' || event.key === 'S')) {
                    console.log("✅ Ctrl+S detected! Preventing default and calling onSave()");
                    event.preventDefault();
                    event.stopPropagation();
                    this.onSave();
                }
            };

            console.log("🟢 Adding keydown event listener to document (capture phase)");

            // Use capture phase to catch events before they bubble
            document.addEventListener('keydown', handleKeyDown, true);

            return () => {
                console.log("🟡 Cleanup: Removing keydown event listener");
                document.removeEventListener('keydown', handleKeyDown, true);
            };
        });
    }

    async onSave() {
        console.log("🔴 onSave() called");
        this.form.error = "";

        if (!this.form.name.trim()) {
            console.log("❌ Validation failed: Name is empty");
            this.form.error = "Name is required.";
            return;
        }

        const phoneVal = this.form.phone.trim();
        if (phoneVal) {
            const digits = phoneVal.replace(/\D/g, "");
            if (digits.length !== 10) {
                console.log("❌ Validation failed: Phone digits =", digits.length);
                this.form.error = "Phone number must be exactly 10 digits.";
                return;
            }
        }

        const emailVal = this.form.email.trim();
        if (emailVal) {
            const emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
            if (!emailRegex.test(emailVal)) {
                console.log("❌ Validation failed: Invalid email format");
                this.form.error = "Please enter a valid email address.";
                return;
            }
        }

        console.log("✅ All validations passed");
        this.form.saving = true;

        try {
            console.log("📤 Calling onCreated with form data:", {
                name: this.form.name.trim(),
                phone: this.form.phone.trim(),
                email: this.form.email.trim(),
                gender: this.form.gender,
                tagId: this.form.tagId,
            });

            await this.props.onCreated({
                name: this.form.name.trim(),
                phone: this.form.phone.trim(),
                email: this.form.email.trim(),
                gender: this.form.gender,
                tagId: this.form.tagId,
            });

            console.log("✅ onCreated succeeded, closing dialog");
            this.props.close();
        } catch (err) {
            console.error("❌ Error in onCreated:", err);
            this.form.error = err.message || "Could not save customer.";
            this.form.saving = false;
        }
    }

    onDiscard() {
        console.log("🔴 onDiscard() called, closing dialog");
        this.props.close();
    }
}

// ─────────────────────────────────────────────
//  Phone Customer Bar
// ─────────────────────────────────────────────
export class PhoneCustomerBar extends Component {
    static template = "pos_cash_customer_contact.PhoneCustomerBar";
    static props = {};

    setup() {
        console.log("🔵 PhoneCustomerBar setup() called");
        this.pos = usePos();
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.state = useState({
            query: "",
            suggestions: [],
            showDropdown: false,
            selectedName: "",
            found: false,
            activeIndex: -1,
        });

        // Track partner IDs deleted from the backend during this POS session
        // so they are filtered out of suggestions without mutating the reactive store.
        this._deletedPartnerIds = new Set();
        // Debounce timer + request counter so only the latest server search is applied
        this._searchTimer = null;
        this._searchSeq = 0;

        // Block the POS SearchBar's document-level capture listener from stealing
        // keystrokes while the phone input is focused.
        // Registered at capture phase (true) so we run before the POS handler
        // and can call stopImmediatePropagation().
        useEffect(() => {
            const blockCapture = (ev) => {
                const inputEl = document.querySelector(".pcb-input");
                if (inputEl && document.activeElement === inputEl) {
                    // Stop all other document-level listeners (including POS SearchBar).
                    // Do NOT call preventDefault — the keystroke must still reach the input.
                    ev.stopImmediatePropagation();
                }
            };
            document.addEventListener("keydown", blockCapture, true);
            document.addEventListener("keyup", blockCapture, true);
            document.addEventListener("keypress", blockCapture, true);
            return () => {
                document.removeEventListener("keydown", blockCapture, true);
                document.removeEventListener("keyup", blockCapture, true);
                document.removeEventListener("keypress", blockCapture, true);
            };
        });

        console.log("🔵 PhoneCustomerBar initialized");
    }

    // ── Resolve which tag to auto-assign based on POS config name ──
    // Matches if the POS name contains the tag name (case-insensitive)
    async _getAutoTag() {
        console.log("🔍 _getAutoTag() called");
        try {
            const posName = (this.pos.config.name || "").toUpperCase();
            console.log("POS Config Name:", posName);

            // Load all tags from res.partner.category
            const tags = await this.orm.searchRead(
                "res.partner.category",
                [],
                ["id", "name"],
                { limit: 100 }
            );

            console.log("Available tags:", tags);

            // Find the first tag whose name appears in the POS config name
            const matched = tags.find(
                (t) => posName.includes(t.name.toUpperCase())
            );

            console.log("Matched tag:", matched);
            return matched ? { id: matched.id, name: matched.name } : null;
        } catch (e) {
            console.warn("Could not resolve auto tag:", e);
            return null;
        }
    }

    // ── Server-side search ──
    // Odoo 18/19 POS does not preload every customer, so we query the DB.
    // Suggestions are plain rows from the server (always displayable);
    // the record is loaded into the POS store only when it is selected.
    async _searchPartners(query) {
        const q = (query || "").trim();
        console.log("🔎 [PCB] _searchPartners called with:", q);
        if (q.length < MIN_CHARS) return [];

        const digits = q.replace(/\D/g, "");
        const domain = [
            "|", "|", "|",
            ["name", "ilike", q],
            ["phone", "ilike", q],
            ["mobile", "ilike", q],
            ["email", "ilike", q],
        ];
        if (digits.length >= MIN_CHARS && digits !== q) {
            domain.unshift("|");
            domain.push(["phone", "ilike", digits]);
        }

        const rows = await this.orm.searchRead(
            "res.partner",
            domain,
            ["id", "name", "phone", "mobile", "email"],
            { limit: 8 }
        );
        console.log("🔎 [PCB] rows from server:", rows);
        return rows.filter((r) => !this._deletedPartnerIds.has(r.id));
    }

    // Make sure the partner exists in the POS store and return that record
    async _loadPartnerInPos(partnerId) {
        let rec = this.pos.models["res.partner"].find((p) => p.id === partnerId);
        if (rec) return rec;
        try {
            await this.pos.data.searchRead(
                "res.partner",
                [["id", "=", partnerId]],
                [],
                { load: false }
            );
        } catch (e) {
            console.error("❌ [PCB] pos.data.searchRead failed:", e);
        }
        rec = this.pos.models["res.partner"].find((p) => p.id === partnerId);
        console.log("🔎 [PCB] partner in POS store after load:", rec);
        return rec;
    }

    _scheduleSearch(query) {
        clearTimeout(this._searchTimer);
        if (!query || query.length < MIN_CHARS) {
            this.state.suggestions = [];
            return;
        }
        this._searchTimer = setTimeout(async () => {
            const seq = ++this._searchSeq;
            try {
                const results = await this._searchPartners(query);
                if (seq !== this._searchSeq) return; // stale response
                this.state.suggestions = results;
                this.state.activeIndex = -1;

                // Exact 10-digit phone match -> auto select
                const digits = query.replace(/\D/g, "");
                if (digits.length === 10) {
                    const exact = results.find(
                        (p) => (p.phone || p.mobile || "").replace(/\D/g, "").endsWith(digits)
                    );
                    if (exact) {
                        await this.onSelectSuggestion(null, exact);
                    }
                }
            } catch (e) {
                console.error("❌ [PCB] Customer search failed:", e);
                this.notification.add("Customer search failed: " + (e.message || e), {
                    type: "danger",
                });
            }
        }, 250);
    }

    onKeyDown(ev) {
        // ALWAYS stop immediate propagation so Odoo's POS SearchBar capture-phase
        // listener cannot steal keystrokes while this input is focused.
        ev.stopPropagation();
        ev.stopImmediatePropagation();

        if (!this.state.showDropdown) return;

        // Build full list: suggestions + "Create" + "Create and edit"
        const totalItems = this.state.suggestions.length + 2;

        if (ev.key === "ArrowDown") {
            ev.preventDefault();
            this.state.activeIndex = (this.state.activeIndex + 1) % totalItems;
            this._scrollActiveIntoView();
        } else if (ev.key === "ArrowUp") {
            ev.preventDefault();
            this.state.activeIndex = (this.state.activeIndex - 1 + totalItems) % totalItems;
            this._scrollActiveIntoView();
        } else if (ev.key === "Enter") {
            ev.preventDefault();
            const idx = this.state.activeIndex;
            if (idx >= 0 && idx < this.state.suggestions.length) {
                // Select a suggestion
                const partner = this.state.suggestions[idx];
                this.onSelectSuggestion(ev, partner);
            } else if (idx === this.state.suggestions.length) {
                // "Create [query]"
                this.onQuickCreate();
            } else if (idx === this.state.suggestions.length + 1) {
                // "Create and edit..."
                this.onCreateAndEdit();
            } else if (this.state.suggestions.length === 1) {
                // If nothing highlighted but only one result, select it
                this.onSelectSuggestion(ev, this.state.suggestions[0]);
            }
        }
    }

    _scrollActiveIntoView() {
        // Use setTimeout to let OWL re-render first
        setTimeout(() => {
            const dropdown = document.querySelector(".pcb-dropdown");
            if (!dropdown) return;
            const items = dropdown.querySelectorAll(".pcb-dropdown-item, .pcb-create-row");
            const active = items[this.state.activeIndex];
            if (active) {
                active.scrollIntoView({ block: "nearest" });
            }
        }, 0);
    }

    onInput(ev) {
        const query = ev.target.value;
        this.state.query = query;
        this.state.found = false;
        this.state.selectedName = "";
        this.state.activeIndex = -1;
        this._searchSeq++; // invalidate in-flight searches

        if (!query) {
            clearTimeout(this._searchTimer);
            this.pos.getOrder().setPartner(false);
            this.state.suggestions = [];
            this.state.showDropdown = false;
            return;
        }

        this.pos.getOrder().setPartner(false);
        this.state.suggestions = [];
        this.state.showDropdown = query.length >= MIN_CHARS;
        this._scheduleSearch(query);
    }

    async onSelectSuggestion(ev, partner) {
        // Make sure the partner is still active in the DB and load it into POS
        const dbCheck = await this.orm.searchRead(
            "res.partner",
            [["id", "=", partner.id], ["active", "=", true]],
            ["id"],
            { limit: 1 }
        );

        if (!dbCheck.length) {
            this._deletedPartnerIds.add(partner.id);
            this.state.suggestions = this.state.suggestions.filter((p) => p.id !== partner.id);
            this.notification.add(
                `Customer "${partner.name}" no longer exists. Please create a new one.`,
                { type: "danger", sticky: false }
            );
            return;
        }

        const posPartner = await this._loadPartnerInPos(partner.id);
        if (!posPartner) {
            this.notification.add(
                `Could not load customer "${partner.name}" into the POS.`,
                { type: "danger", sticky: false }
            );
            return;
        }

        this.pos.getOrder().setPartner(posPartner);
        this.state.query = posPartner.phone || posPartner.mobile || posPartner.name;
        this.state.selectedName = posPartner.name;
        this.state.found = true;
        this.state.showDropdown = false;
        this.state.suggestions = [];
        this.state.activeIndex = -1;
    }

    onClear() {
        this.state.query = "";
        this.state.found = false;
        this.state.selectedName = "";
        this.state.suggestions = [];
        this.state.showDropdown = false;
        this.state.activeIndex = -1;
        this.pos.getOrder().setPartner(false);
    }

    onBlur() {
        setTimeout(() => { this.state.showDropdown = false; }, 200);
    }

    onFocus() {
        if (this.state.query && this.state.query.length >= MIN_CHARS && !this.state.found) {
            this.state.showDropdown = true;
            this._scheduleSearch(this.state.query);
        }
    }

    async _getCashCustomerParentId() {
        // Resolved on the server (case-insensitive, created if missing)
        // so every new POS customer goes under the one CASH CUSTOMER parent.
        return await this.orm.call("res.partner", "get_cash_customer_parent_id", []);
    }

    async _doCreate(formData) {
        const nameLower = formData.name.trim().toLowerCase();

        // ── Duplicate guard: check in-memory POS partner list first ──
        const existing = this.pos.models["res.partner"].find(
            (p) => p.name && p.name.trim().toLowerCase() === nameLower
        );
        if (existing) {
            // Verify this in-memory partner still exists in the DB (not deleted from backend)
            const dbVerify = await this.orm.searchRead(
                "res.partner",
                [["id", "=", existing.id], ["active", "=", true]],
                ["id"],
                { limit: 1 }
            );
            if (!dbVerify.length) {
                // Partner was deleted from backend — purge stale record from POS memory
                const idx = this.pos.models["res.partner"].indexOf(existing);
                if (idx !== -1) {
                    this.pos.models["res.partner"].splice(idx, 1);
                }
                // Fall through to DB duplicate check and then creation
            } else {
                this.pos.getOrder().setPartner(existing);
                this.state.query = existing.phone || existing.name;
                this.state.found = true;
                this.state.selectedName = existing.name;
                this.state.showDropdown = false;
                this.notification.add(
                    `Customer "${existing.name}" already exists and has been selected.`,
                    { type: "warning", sticky: false }
                );
                return;
            }
        }

        // ── Duplicate guard: also check the database (partner may not be loaded in POS) ──
        const dbDupes = await this.orm.searchRead(
            "res.partner",
            [["name", "=ilike", formData.name.trim()], ["active", "=", true]],
            ["id", "name", "phone"],
            { limit: 1 }
        );
        if (dbDupes.length) {
            const dupe = dbDupes[0];
            // Load into POS local store if not already there
            await this.pos.data.searchRead(
                "res.partner",
                [["id", "=", dupe.id]],
                [],
                { load: false }
            );
            const loadedPartner = this.pos.models["res.partner"].find(
                (p) => p.id === dupe.id
            );
            const partnerToSet = loadedPartner || dupe;
            this.pos.getOrder().setPartner(partnerToSet);
            this.state.query = dupe.phone || dupe.name;
            this.state.found = true;
            this.state.selectedName = dupe.name;
            this.state.showDropdown = false;
            this.notification.add(
                `Customer "${dupe.name}" already exists and has been selected.`,
                { type: "warning", sticky: false }
            );
            return;
        }

        const parentId = await this._getCashCustomerParentId();

        const vals = {
            name: formData.name,
            phone: formData.phone || false,
            email: formData.email || false,
            gender: formData.gender || false,
            parent_id: parentId,
            customer_rank: 1,
        };

        // Attach the contact tag if resolved
        if (formData.tagId) {
            vals.category_id = [[4, formData.tagId]];  // ORM command 4 = link existing
        }

        const rawId = await this.orm.create("res.partner", [vals]);
        const partnerId = Array.isArray(rawId) ? rawId[0] : rawId;

        await this.pos.data.searchRead(
            "res.partner",
            [["id", "=", partnerId]],
            [],
            { load: false }
        );

        const newPartner = this.pos.models["res.partner"].find(
            (p) => p.id === partnerId
        );

        if (newPartner) {
            this.pos.getOrder().setPartner(newPartner);
            this.state.query = newPartner.phone || newPartner.name;
            this.state.found = true;
            this.state.selectedName = newPartner.name;
            this.state.showDropdown = false;
            this.notification.add(
                `Customer created: ${newPartner.name}`,
                { type: "success", sticky: false }
            );
        }
    }

    // "Create [query]" quick create from dropdown
    async onQuickCreate() {
        this.state.showDropdown = false;
        const query = this.state.query.trim();
        if (!query) return;

        const looksLikePhone = /^\d+$/.test(query);
        if (looksLikePhone && query.replace(/\D/g, "").length !== 10) {
            this.notification.add(
                "Phone number must be exactly 10 digits.",
                { type: "danger", sticky: false }
            );
            return;
        }

        // ── Duplicate guard (quick path): match by name in POS memory ──
        if (!looksLikePhone) {
            const nameLower = query.toLowerCase();
            const memMatch = this.pos.models["res.partner"].find(
                (p) => p.name && p.name.trim().toLowerCase() === nameLower
            );
            if (memMatch) {
                this.pos.getOrder().setPartner(memMatch);
                this.state.query = memMatch.phone || memMatch.name;
                this.state.found = true;
                this.state.selectedName = memMatch.name;
                this.notification.add(
                    `Customer "${memMatch.name}" already exists and has been selected.`,
                    { type: "warning", sticky: false }
                );
                return;
            }
        }

        const autoTag = await this._getAutoTag();

        await this._doCreate({
            name: query,
            phone: looksLikePhone ? query : "",
            email: "",
            tagId: autoTag ? autoTag.id : false,
        });
    }

    // "Create and edit..." — open full dialog with tag pre-filled
    async onCreateAndEdit() {
        console.log("🔴 onCreateAndEdit() called");
        this.state.showDropdown = false;
        const autoTag = await this._getAutoTag();

        console.log("🔴 Opening CreateCustomerDialog with autoTag:", autoTag);
        this.dialog.add(CreateCustomerDialog, {
            phone: this.state.query,
            autoTag: autoTag,
            onCreated: async (formData) => {
                console.log("🔴 CreateCustomerDialog onCreated callback triggered");
                await this._doCreate(formData);
            },
        });
    }
}

patch(ProductScreen, {
    components: {
        ...ProductScreen.components,
        PhoneCustomerBar,
    },
});

console.log("✅ [PCB] phone_customer_bar.js v3 (server-side search) loaded");