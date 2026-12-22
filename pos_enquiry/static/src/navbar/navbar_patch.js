/** @odoo-module **/
// patch() adds a method to Odoo's Navbar without editing the core file.
import { patch } from "@web/core/utils/patch";
import { Navbar } from "@point_of_sale/app/components/navbar/navbar";
import { EnquiryPopup } from "../enquiry_popup/enquiry_popup";

patch(Navbar.prototype, {
    onClickEnquiry() {
        this.dialog.add(EnquiryPopup, {});
    },
});
