(function() {
	try {
		var e = typeof globalThis < "u" ? globalThis : typeof window < "u" ? window : typeof global < "u" ? global : typeof self < "u" ? self : {}, t = new e.Error().stack;
		t && (e._sentryDebugIds = e._sentryDebugIds || {}, e._sentryDebugIds[t] = "7a2266be-8f19-4d34-978e-9ca8e88e96ac", e._sentryDebugIdIdentifier = "sentry-dbid-7a2266be-8f19-4d34-978e-9ca8e88e96ac");
	} catch {}
})();
import { Button as e, LinkButton as t, Note as n, Progress as r, REPAIRS_KEY as i, RESULT_PANEL as a, RESULT_SECTION as o, SectionHeading as s, StatusLabel as c, Switch as l, apiSend as u, confirmModal as d, cx as f, fetchRepairs as p, fmtSize as m, i2 as h, interfaceLanguage as g, localizeRepairs as _, queryClient as v, quoted as y, repairCenterPanelSkeleton as b, require_jsx_runtime as x, t as S, useAction as C, useQuery as w, withBackoff as T } from "./peach-app.js";
import { Page as E } from "./peach-app.page-QAncjzM1.js";
// src/react/settings/repair-center.tsx
var D = x(), O = {
	done: [S("settings:shared.completed"), "success"],
	succeeded: [S("settings:shared.completed"), "success"],
	complete: [S("settings:shared.completed"), "success"],
	running: [S("settings:shared.inProgress"), "progress"],
	pending: [S("settings:repairCenter.queued"), "neutral"],
	waiting: [S("settings:repairCenter.awaitingConfirmation"), "warning"],
	deferred: [S("settings:repairCenter.deferred"), "neutral"],
	failed: [S("settings:repairCenter.needsRetry"), "error"],
	none: [S("settings:repairCenter.nothingToDo"), "neutral"]
}, k = {
	files: S("settings:repairCenter.groups.files"),
	catalog: S("settings:repairCenter.groups.catalog"),
	people: S("settings:repairCenter.groups.people"),
	follow: S("settings:repairCenter.groups.follow"),
	records: S("settings:repairCenter.groups.records")
}, A = (e) => e.reduce((e, t) => {
	let n = e[e.length - 1];
	return n && n[0] === t.group ? n[1].push(t) : e.push([t.group, [t]]), e;
}, []), j = (e = 0) => e.toLocaleString(), M = (e) => (/* @__PURE__ */ new Date(e * 1e3)).toLocaleString(g, {
	year: "numeric",
	month: "2-digit",
	day: "2-digit",
	hour: "2-digit",
	minute: "2-digit"
}), N = (e) => S("settings:repairCenter.filesAndSize", {
	count: e.files || 0,
	size: m(e.bytes || 0)
}), P = (e) => e.state === "running" && !!e.total, F = (e) => !!e.estimating || e.state === "running", I = T((e) => e?.items.some(F) ? 2e3 : !1), L = /* @__PURE__ */ new Set([
	"mount",
	"cooldown",
	"cost"
]), R = (e) => S(`settings:repairCenter.deferReasons.${L.has(e) ? e : "retry"}`);
function z(e) {
	let t = Object.entries(e.deferred || {}).filter(([, e]) => e > 0), n = t.reduce((e, [, t]) => e + t, 0), r = [];
	if (n) {
		let e = t.length === 1 ? R(t[0][0]) : t.map(([e, t]) => S("settings:repairCenter.deferReasonCount", {
			reason: R(e),
			count: t
		})).join(S("shell:format.clauseSeparator"));
		r.push(S("settings:repairCenter.deferredNote", {
			count: n,
			reason: e
		}));
	}
	return e.failed && r.push(S("settings:repairCenter.failedNote", {
		count: e.failed,
		place: y(S("settings:upgradeRepairs.title"))
	})), r.length ? /* @__PURE__ */ (0, D.jsx)("span", {
		className: "text-caption-1-regular text-text-secondary",
		children: r.join(S("shell:format.semicolonSeparator"))
	}) : null;
}
function B(e) {
	return e.estimating ? S("settings:repairCenter.estimating") : e.state === "failed" && e.error ? e.error : e.files ? S("settings:repairCenter.reclaimable", { size: m(e.bytes || 0) }) : e.state === "pending" && e.online ? S("settings:repairCenter.pendingChecks", { count: e.pending || 0 }) : e.state === "waiting" && e.backed_up ? S("settings:repairCenter.pendingFixes", { count: e.pending || 0 }) : e.covers ? S("settings:repairCenter.pendingCovers", { count: e.covers }) : e.state === "waiting" ? e.pending ? S("settings:repairCenter.pendingRecheck", { count: e.pending }) : "" : P(e) ? "" : e.total ? `${j(e.done)} / ${j(e.total)}` : e.changed ? S("settings:repairCenter.changedCount", { count: e.changed }) : "";
}
function V({ id: e, title: t, description: n, progress: r, options: i, children: a }) {
	return /* @__PURE__ */ (0, D.jsxs)("div", {
		id: e,
		className: f(o, "flex flex-wrap items-center justify-between gap-x-4 gap-y-2"),
		children: [/* @__PURE__ */ (0, D.jsxs)("div", {
			className: "flex min-w-0 flex-1 flex-col gap-0.5",
			children: [
				/* @__PURE__ */ (0, D.jsx)("span", {
					className: "text-body-medium text-text-primary",
					children: t
				}),
				/* @__PURE__ */ (0, D.jsx)("span", {
					className: "text-body-2-regular text-text-secondary",
					children: n
				}),
				i,
				r ? /* @__PURE__ */ (0, D.jsx)("div", {
					className: "pt-2",
					children: r
				}) : null
			]
		}), /* @__PURE__ */ (0, D.jsx)("div", {
			className: "flex shrink-0 items-center gap-3",
			children: a
		})]
	});
}
function H({ item: e }) {
	return /* @__PURE__ */ (0, D.jsxs)("div", {
		className: "flex items-center gap-3",
		children: [/* @__PURE__ */ (0, D.jsx)("div", {
			className: "min-w-0 flex-1",
			children: /* @__PURE__ */ (0, D.jsx)(r, {
				label: S("settings:repairCenter.itemProgress", { title: e.title }),
				value: e.done || 0,
				max: e.total
			})
		}), /* @__PURE__ */ (0, D.jsxs)("span", {
			className: "shrink-0 text-caption-1-regular text-text-secondary tabular-nums",
			children: [
				j(e.done),
				" / ",
				j(e.total)
			]
		})]
	});
}
function U(e) {
	let t = z(e);
	return P(e) ? t ? /* @__PURE__ */ (0, D.jsxs)("div", {
		className: "flex flex-col gap-1.5",
		children: [/* @__PURE__ */ (0, D.jsx)(H, { item: e }), t]
	}) : /* @__PURE__ */ (0, D.jsx)(H, { item: e }) : t;
}
function W() {
	let r = w({
		queryKey: i,
		queryFn: ({ signal: e }) => p(e),
		refetchInterval: I
	}), o = r.data, f = C(), m = (e) => v.setQueryData(i, e), g = async (e, t) => _(await u(`/api/configuration/repairs/${e.id}`, {}, "POST", t)), y = (e) => void f.run("cover-automatic", async (t) => _(await u("/api/configuration/repairs/cover-artwork/automatic", { enabled: e }, "PUT", t)), m), x = (e) => e.backed_up ? void d({
		title: S("settings:repairCenter.applyTitle", { title: e.title }),
		body: S("settings:repairCenter.applyBody", { count: e.pending || 0 }),
		confirmLabel: S("settings:shared.start"),
		onConfirm: async () => m(await g(e))
	}) : e.files === void 0 ? void f.run(e.id, (t) => g(e, t), m) : void d({
		title: S("settings:repairCenter.deleteTitle", { title: e.title }),
		body: S("settings:repairCenter.deleteBody", { amount: N(e) }),
		confirmLabel: S("settings:repairCenter.deleteSnapshots"),
		danger: !0,
		holdToConfirm: !0,
		onConfirm: async () => m(await g(e))
	}), T = (e) => e.filter((e) => e.mode === "confirm" && e.state === "waiting" && !e.estimating), j = (e, t) => void d({
		title: t,
		body: e.some((e) => e.files !== void 0) ? S("settings:repairCenter.startManyBodyDelete") : S("settings:repairCenter.startManyBody"),
		items: e.map((e) => S("settings:repairCenter.startManyItem", {
			title: e.title,
			amount: e.files === void 0 ? B(e) : N(e)
		})),
		confirmLabel: S("settings:shared.start"),
		danger: e.some((e) => e.files !== void 0),
		holdToConfirm: e.some((e) => e.files !== void 0),
		onConfirm: async () => {
			for (let t of e) m(await g(t));
		}
	}), P = (e) => e.backups.length ? e.backups.some((e) => e.exists) ? /* @__PURE__ */ (0, D.jsx)(t, {
		href: "/settings/maintenance#ledgerBackups",
		size: "small",
		trailingIcon: h,
		children: S("settings:repairCenter.preRepairBackup")
	}) : /* @__PURE__ */ (0, D.jsx)("span", {
		className: "text-body-2-regular text-text-tertiary",
		children: S("settings:repairCenter.backupCleaned")
	}) : null, F = f.error || (r.error ? r.error.message : ""), L = o ? T(o.items) : [], R = new Set(L.map((e) => e.group)).size;
	return /* @__PURE__ */ (0, D.jsxs)(E, { children: [
		F ? /* @__PURE__ */ (0, D.jsx)(n, {
			tone: "error",
			children: F
		}) : null,
		o && R > 1 ? /* @__PURE__ */ (0, D.jsx)(n, {
			tone: "info",
			action: /* @__PURE__ */ (0, D.jsx)(e, {
				size: "small",
				disabled: !o.available || !!f.busy,
				onClick: () => j(L, S("settings:repairCenter.startAllTitle")),
				children: S("settings:repairCenter.startAll")
			}),
			children: S("settings:repairCenter.waitingCount", { count: L.length })
		}) : null,
		o?.items.length ? A(o.items).map(([t, n]) => /* @__PURE__ */ (0, D.jsxs)("section", {
			"aria-labelledby": `repair-group-${t}`,
			className: "flex flex-col gap-4",
			children: [/* @__PURE__ */ (0, D.jsxs)("div", {
				className: "flex flex-wrap items-center justify-between gap-3",
				children: [/* @__PURE__ */ (0, D.jsx)(s, {
					id: `repair-group-${t}`,
					children: k[t] || t
				}), T(n).length > 1 ? /* @__PURE__ */ (0, D.jsx)(e, {
					size: "small",
					disabled: !o.available || !!f.busy,
					onClick: () => j(T(n), S("settings:repairCenter.startGroupTitle", { group: k[t] || t })),
					children: S("settings:repairCenter.startGroup")
				}) : null]
			}), /* @__PURE__ */ (0, D.jsx)("div", {
				className: a,
				children: n.map((t) => {
					let [n, r] = O[t.state] || O.none, i = B(t);
					return /* @__PURE__ */ (0, D.jsxs)(V, {
						id: `repair-item-${t.id}`,
						title: t.title,
						description: t.summary,
						options: t.automatic === void 0 ? null : /* @__PURE__ */ (0, D.jsxs)("div", {
							className: "flex flex-col gap-1 pt-2",
							children: [/* @__PURE__ */ (0, D.jsx)(l, {
								isSelected: t.automatic,
								isDisabled: !o.available || !!f.busy,
								onChange: y,
								"aria-describedby": "cover-automatic-help",
								children: S("settings:repairCenter.coverAutomatic")
							}), /* @__PURE__ */ (0, D.jsx)("span", {
								id: "cover-automatic-help",
								className: "text-body-2-regular text-text-secondary",
								children: S("settings:repairCenter.coverAutomaticHelp")
							})]
						}),
						progress: U(t),
						children: [i ? /* @__PURE__ */ (0, D.jsx)("span", {
							className: "text-body-2-regular text-text-secondary",
							children: i
						}) : null, t.mode === "confirm" && t.state === "waiting" ? /* @__PURE__ */ (0, D.jsx)(e, {
							size: "small",
							disabled: !o.available || !!f.busy || t.estimating,
							onClick: () => x(t),
							children: S("settings:shared.start")
						}) : /* @__PURE__ */ (0, D.jsx)(c, {
							tone: r,
							children: n
						})]
					}, t.id);
				})
			})]
		}, t)) : /* @__PURE__ */ (0, D.jsxs)("section", {
			"aria-labelledby": "repair-items",
			className: "flex flex-col gap-4",
			children: [/* @__PURE__ */ (0, D.jsx)(s, {
				id: "repair-items",
				children: S("settings:repairCenter.itemsHeading")
			}), o ? /* @__PURE__ */ (0, D.jsx)("p", {
				className: "text-body-2-regular text-text-secondary",
				children: S("settings:repairCenter.empty")
			}) : /* @__PURE__ */ (0, D.jsx)("div", {
				className: "contents",
				"data-skeleton": "",
				"aria-busy": "true",
				"aria-label": S("settings:repairCenter.loadingItems"),
				dangerouslySetInnerHTML: { __html: b() }
			})]
		}),
		o?.history.length ? /* @__PURE__ */ (0, D.jsxs)("section", {
			"aria-labelledby": "repair-history",
			className: "flex flex-col gap-4",
			children: [/* @__PURE__ */ (0, D.jsx)(s, {
				id: "repair-history",
				children: S("settings:repairCenter.history")
			}), /* @__PURE__ */ (0, D.jsx)("div", {
				className: a,
				children: o.history.map((e) => /* @__PURE__ */ (0, D.jsx)(V, {
					title: e.title,
					description: `${M(e.at)} · ${e.changed ? S("settings:repairCenter.changedCount", { count: e.changed }) : S("settings:repairCenter.noChanges")}`,
					children: P(e)
				}, e.id))
			})]
		}) : null
	] });
}
export { W as RepairCenterPage, I as repairsInterval };

//# debugId=7a2266be-8f19-4d34-978e-9ca8e88e96ac