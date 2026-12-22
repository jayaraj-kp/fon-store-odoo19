/** @odoo-module **/
// The popup component: holds the typed values, checks them and saves them.
import { Component, useState } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { _t } from "@web/core/l10n/translation";
import { useService } from "@web/core/utils/hooks";
import { usePos } from "@point_of_sale/app/hooks/pos_hook";

export class EnquiryPopup extends Component {
    static template = "pos_enquiry.EnquiryPopup";
    static components = { Dialog };
    static props = { close: Function };

    setup() {
        this.pos = usePos();
        this.notification = useService("notification");
        // useState makes the screen update when these values change.
        this.state = useState({
            customerNumber: this.pos.getOrder()?.getPartner()?.phone || "",
            productName: "",
            productCategoryId: "",
            enquiryCategoryId: "",
            otherCategory: "",
            showSuggestions: false,
            tagSearch: "",
            // The shop's own tag is already selected when the popup opens.
            tagIds: this.getShopTagIds(),
            showTags: false,
            description: "",
            saving: false,
        });
    }

    // Tags matching the POS name, e.g. POS "CHELARI" selects
    // "CUSTOMERS / MALAPPURAM / MLP South / CHELARI".
    getShopTagIds() {
        // Upper case, punctuation turned into spaces: "Fon-Store chelari" -> " FON STORE CHELARI "
        const clean = (text) => ` ${text.toUpperCase().replace(/[^\p{L}\p{M}\p{N}]+/gu, " ").trim()} `;
        const shop = clean(this.pos.config.name);
        const tags = this.pos.models["res.partner.category"].getAll();
        return tags
            .filter((tag) => {
                // Skip parent tags: only the last level names a shop.
                const isParent = tags.some((other) =>
                    other.display_name.startsWith(`${tag.display_name} / `)
                );
                const lastPart = clean(tag.display_name.split(" / ").pop());
                return !isParent && lastPart.trim() && shop.includes(lastPart);
            })
            .map((tag) => tag.id);
    }

    // Records already downloaded when the POS opened.
    get productCategories() {
        return this.pos.models["product.category"]
            .getAll()
            .map((c) => ({
                id: c.id,
                name: c.parent_id ? `${c.parent_id.name} / ${c.name}` : c.name,
            }))
            .sort((a, b) => a.name.localeCompare(b.name));
    }

    get enquiryCategories() {
        // Sort a COPY: sorting the store's own list changes it during rendering,
        // which triggers another render, forever.
        return [...this.pos.models["pos.enquiry.category"].getAll()].sort(
            (a, b) => a.sequence - b.sequence
        );
    }

    // Up to 8 POS products whose name contains every typed word.
    get productSuggestions() {
        const words = this.state.productName.toLowerCase().split(/\s+/).filter(Boolean);
        if (!this.state.showSuggestions || !words.length) {
            return [];
        }
        return this.pos.models["product.template"]
            .filter((p) => words.every((word) => p.name.toLowerCase().includes(word)))
            .slice(0, 8);
    }

    onProductInput() {
        this.state.showSuggestions = true;
    }

    hideSuggestions() {
        this.state.showSuggestions = false;
    }

    // Picking a suggestion fills the name and, if it has one, the category.
    selectProduct(product) {
        this.state.productName = product.name;
        this.state.productCategoryId = product.categ_id ? String(product.categ_id.id) : "";
        this.hideSuggestions();
    }

    // True when the chosen enquiry category needs extra text ("Others").
    get isOther() {
        const id = Number(this.state.enquiryCategoryId);
        return Boolean(this.enquiryCategories.find((c) => c.id === id)?.is_other);
    }

    // Tags already picked, shown as chips.
    get selectedTags() {
        return this.pos.models["res.partner.category"]
            .getAll()
            .filter((tag) => this.state.tagIds.includes(tag.id));
    }

    // Tags not yet picked that contain the typed text (first 20).
    get tagSuggestions() {
        if (!this.state.showTags) {
            return [];
        }
        const search = this.state.tagSearch.trim().toLowerCase();
        return this.pos.models["res.partner.category"]
            .filter(
                (tag) =>
                    !this.state.tagIds.includes(tag.id) &&
                    tag.display_name.toLowerCase().includes(search)
            )
            .slice(0, 20);
    }

    showTagList() {
        this.state.showTags = true;
    }

    hideTagList() {
        this.state.showTags = false;
    }

    addTag(tag) {
        this.state.tagIds.push(tag.id);
        this.state.tagSearch = "";
        this.hideTagList();
    }

    removeTag(tagId) {
        this.state.tagIds = this.state.tagIds.filter((id) => id !== tagId);
    }

    // Confirm stays disabled until the required fields are filled.
    get canConfirm() {
        const { customerNumber, productName, enquiryCategoryId, saving } = this.state;
        const otherMissing = this.isOther && !this.state.otherCategory.trim();
        return Boolean(
            customerNumber.trim() &&
                productName.trim() &&
                enquiryCategoryId &&
                !otherMissing &&
                !saving
        );
    }

    async confirm() {
        if (!this.canConfirm) {
            return;
        }
        this.state.saving = true; // prevents saving twice on a double click
        try {
            await this.pos.data.call("pos.enquiry", "create", [
                [
                    {
                        customer_number: this.state.customerNumber.trim(),
                        product_name: this.state.productName.trim(),
                        // Dropdown values are text; the server needs numbers.
                        product_category_id: Number(this.state.productCategoryId) || false,
                        enquiry_category_id: Number(this.state.enquiryCategoryId),
                        other_category: this.isOther ? this.state.otherCategory.trim() : false,
                        description: this.state.description.trim(),
                        // [6, 0, ids] means "set exactly these tags".
                        tag_ids: [[6, 0, [...this.state.tagIds]]],
                        config_id: this.pos.config.id,
                    },
                ],
            ]);
        } catch {
            // Keep the popup open so nothing typed is lost.
            this.state.saving = false;
            this.notification.add(_t("Enquiry not saved. Check the connection and try again."), {
                type: "danger",
            });
            return;
        }
        this.notification.add(_t("Enquiry saved"), { type: "success" });
        this.props.close();
    }
}