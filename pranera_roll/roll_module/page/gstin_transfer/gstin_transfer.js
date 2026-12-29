// Desk dashboard: invoices between our own GSTINs and their purchase receipts.
// Same numbers as the Roll App page - both call api/gstin_transfer.list_transfers,
// which checks the user's right to read Sales Invoices.
frappe.pages["gstin-transfer"].on_page_load = function (wrapper) {
	wrapper.gstin_transfer = new GstinTransferDashboard(wrapper);
};
// Coming back from an invoice or receipt: statuses may have changed
frappe.pages["gstin-transfer"].on_page_show = function (wrapper) {
	wrapper.gstin_transfer && wrapper.gstin_transfer.refresh();
};

class GstinTransferDashboard {
	constructor(wrapper) {
		this.page = frappe.ui.make_app_page({ parent: wrapper, title: __("GSTIN Transfer"), single_column: true });
		this.tab = "open";
		this.rows = [];
		this.seq = 0;
		this.page.set_primary_action(__("Refresh"), () => this.refresh(), "refresh");
		this.page.add_inner_button(__("Sell / Receive in Roll App"), () => window.open("/roll-app/gstin-transfer", "_blank"));
		this.page.add_menu_item(__("Download CSV"), () => this.download());
		const field = (df) => this.page.add_field({ change: () => !this.setting && this.refresh(), ...df });
		this.from = field({ fieldname: "from_gstin", label: __("Sold From"), fieldtype: "Select" });
		this.to = field({ fieldname: "to_gstin", label: __("Received In"), fieldtype: "Select" });
		this.from_date = field({ fieldname: "from_date", label: __("Invoices Since"), fieldtype: "Date" });
		this.to_date = field({ fieldname: "to_date", label: __("Until"), fieldtype: "Date" });
		this.$body = $('<div class="gstin-transfer"></div>').appendTo(this.page.main);
		this.$body.on("click", "[data-tab]", (e) => {
			this.tab = $(e.currentTarget).attr("data-tab");
			this.render();
		});
	}

	async refresh() {
		const mine = ++this.seq;
		if (!this.rows.length) this.$body.html(`<div class="gt-empty">${__("Loading")}…</div>`);
		let data;
		try {
			data = (await frappe.call("pranera_roll.api.gstin_transfer.list_transfers", {
				from_gstin: this.from.get_value() || undefined,
				to_gstin: this.to.get_value() || undefined,
				from_date: this.from_date.get_value() || undefined,
				to_date: this.to_date.get_value() || undefined,
			})).message;
		} catch (e) {
			if (mine === this.seq) this.$body.html(`<div class="gt-empty">${__("Could not load the invoices.")}</div>`);
			return;
		}
		if (mine !== this.seq || !data) return;
		await this.set_filters(data);
		this.rows = data.rows;
		this.capped = data.capped;
		this.render();
	}

	// Fill the filters from the answer without starting another refresh
	async set_filters(data) {
		this.setting = true;
		try {
			const options = data.gstins.map((g) => ({ value: g.gstin, label: `${g.state} (${g.gstin.slice(0, 2)})` }));
			for (const [control, value] of [[this.from, data.from_gstin], [this.to, data.to_gstin]]) {
				if (!control.df.options) {
					control.df.options = [{ value: "", label: "" }, ...options];
					control.refresh();
				}
				if ((control.get_value() || "") !== (value || "")) await control.set_value(value || "");
			}
			if (!this.from_date.get_value()) await this.from_date.set_value(data.from_date);
		} finally {
			this.setting = false;
		}
	}

	pick(tab) {
		if (tab === "open") return this.rows.filter((r) => r.status !== "Received");
		if (tab === "wrong") return this.rows.filter((r) => r.warnings.length);
		return this.rows.filter((r) => r.status === tab);
	}

	render() {
		const tabs = [
			["open", __("Not Fully Received"), "gray"], ["Pending", __("No Receipt Yet"), "red"],
			["Draft Receipt", __("Draft Receipt"), "orange"], ["Partly Received", __("Partly Received"), "blue"],
			["Received", __("Received"), "green"], ["wrong", __("Receipts to Correct"), "red"],
		];
		const tiles = tabs.map(([key, label, color]) => {
			const list = this.pick(key);
			return `<button type="button" class="gt-tile ${this.tab === key ? "gt-tile-on" : ""}" data-tab="${key}" aria-pressed="${this.tab === key}">
				<span class="indicator-pill no-indicator-dot ${color}">${list.length}</span>
				<span class="gt-tile-label">${label}</span>
				<span class="text-muted">${this.money(list.reduce((s, r) => s + flt(r.net_total), 0))}</span>
			</button>`;
		}).join("");
		const shown = this.pick(this.tab);
		const head = [__("Invoice"), __("Date"), __("Ship To"), __("Quantity"), __("Rolls Received"), __("Purchase Receipt"), __("Net Total"), __("Status")];
		this.$body.html(`
			<div class="gt-tiles">${tiles}</div>
			${this.capped ? `<p class="text-muted">${__("Showing the latest 500 invoices. Pick a later date to narrow down.")}</p>` : ""}
			<div class="frappe-card gt-card">
				${shown.length ? `<div class="table-responsive"><table class="table gt-table">
					<thead><tr>${head.map((h, i) => `<th class="${i === 6 ? "text-right" : ""}">${h}</th>`).join("")}</tr></thead>
					<tbody>${shown.map((r) => this.row(r)).join("")}</tbody></table></div>`
				: `<div class="gt-empty">${__("No invoices here.")}</div>`}
			</div>`);
	}

	row(r) {
		const esc = frappe.utils.escape_html;
		const link = (doctype, name) => `<a href="${frappe.utils.get_form_link(doctype, name)}">${esc(name)}</a>`;
		const color = { Pending: "red", "Draft Receipt": "orange", "Partly Received": "blue", Received: "green" }[r.status];
		const waiting = r.status === "Received" || r.days <= 0 ? "" : r.days === 1 ? __("1 day") : __("{0} days", [r.days]);
		const receipts = r.receipts.map((p) => link("Purchase Receipt", p.name) + (p.docstatus ? "" : ` (${__("draft")})`)).join("<br>");
		const act = r.status === "Received" ? "" : `<div><a class="btn btn-default btn-xs" href="/roll-app/gstin-transfer?invoice=${encodeURIComponent(r.name)}" target="_blank" rel="noopener">${__("Receive")}</a></div>`;
		const warnings = r.warnings.map((w) => `<div class="${w.level === "error" ? "text-danger" : "text-warning"}">${esc(w.text)}</div>`).join("");
		return `<tr>
			<td>${link("Sales Invoice", r.name)}</td>
			<td>${frappe.datetime.str_to_user(r.posting_date)}<div class="text-muted">${waiting}</div></td>
			<td>${esc(r.ship_to || r.customer_name || "")}</td>
			<td>${this.quantity(r)}</td>
			<td>${r.rolls_sent ? `${r.rolls_received} / ${r.rolls_sent}` : r.rolls_received || `<span class="text-muted">${__("No packing list")}</span>`}</td>
			<td>${receipts || `<span class="text-muted">${__("None")}</span>`}${act}</td>
			<td class="text-right">${this.money(r.net_total)}</td>
			<td><span class="indicator-pill ${color}">${__(r.status)}</span></td>
		</tr>${warnings ? `<tr class="gt-warn"><td colspan="8">${warnings}</td></tr>` : ""}`;
	}

	quantity(r) {
		const n = (v) => flt(v, 3).toLocaleString("en-IN");
		return r.units.map((u) => frappe.utils.escape_html(
			u.received && u.received < u.qty ? __("{0} of {1} {2}", [n(u.received), n(u.qty), u.uom]) : `${n(u.qty)} ${u.uom}`)).join("<br>");
	}

	money(v) {
		return "₹ " + Math.round(flt(v)).toLocaleString("en-IN");
	}

	download() {
		const rows = this.pick(this.tab).map((r) => [
			r.name, r.posting_date, r.ship_to || r.customer_name, r.units.map((u) => `${u.qty} ${u.uom}`).join(" + "),
			r.units.map((u) => `${u.received} ${u.uom}`).join(" + "), r.rolls_sent, r.rolls_received,
			r.receipts.map((p) => p.name).join(", "), r.net_total, r.status, r.warnings.map((w) => w.text).join("; "),
		]);
		frappe.tools.downloadify([["Invoice", "Date", "Ship To", "Invoiced", "Received", "Rolls Sent", "Rolls Received",
			"Purchase Receipt", "Net Total", "Status", "To Correct"], ...rows], null, "GSTIN Transfer");
	}
}
