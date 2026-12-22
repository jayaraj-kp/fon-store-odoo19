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
            description: "",
            saving: false,
        });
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

    // Confirm stays disabled until the required fields are filled.
    get canConfirm() {
        const { customerNumber, productName, enquiryCategoryId, saving } = this.state;
        return Boolean(customerNumber.trim() && productName.trim() && enquiryCategoryId && !saving);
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
                        description: this.state.description.trim(),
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
