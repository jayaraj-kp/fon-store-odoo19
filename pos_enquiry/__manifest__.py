# Manifest: tells Odoo what the module is, what it depends on and which files to load.
{
    "name": "POS Enquiry",
    "version": "19.0.1.0.0",
    "summary": "Record customer enquiries from the POS register",
    "category": "Sales/Point of Sale",
    "author": "Your Company",
    "license": "LGPL-3",
    "depends": ["point_of_sale"],
    # Order matters: security first, then data, then views.
    "data": [
        "security/ir.model.access.csv",
        "security/pos_enquiry_security.xml",
        "data/pos_enquiry_data.xml",
        "views/pos_enquiry_views.xml",
    ],
    # JS and XML for the POS screen go in the POS asset bundle, not the backend one.
    "assets": {
        "point_of_sale._assets_pos": [
            "pos_enquiry/static/src/**/*",
        ],
    },
    "installable": True,
}
