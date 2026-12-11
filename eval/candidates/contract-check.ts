import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { snapshot } from "./diff-reviewer.ts";

const KIND = "reins-contract-check";
const TEST_PATH = /(?:^|\/)(?:tests?|testing|test_[^/]*|[^/]*_test\.py)(?:\/|$)/;

/** Python dev experiment only: one opportunity to challenge the patch with an independent oracle. */
export default function contractCheck(pi: ExtensionAPI) {
	let before: Awaited<ReturnType<typeof snapshot>> | undefined;
	let prompted = false;
	pi.on("before_agent_start", async (event, ctx) => {
		if (prompted || event.messageType !== "user") return;
		before = undefined;
		try { before = await snapshot(ctx.cwd); } catch { /* Ignore an incomplete snapshot. */ }
	});
	pi.on("agent_before_settle", async (event, ctx) => {
		if (prompted || !before || event.outcome !== "completed" || event.continue || ctx.signal?.aborted || ctx.hasPendingMessages()) return;
		const baseline = before;
		before = undefined;
		let after: Awaited<ReturnType<typeof snapshot>>;
		try { after = await snapshot(ctx.cwd); } catch { return; }
		const changed = [...new Set([...baseline.keys(), ...after.keys()])].some((path) => {
			if (!path.endsWith(".py") || TEST_PATH.test(path)) return false;
			const old = baseline.get(path);
			const current = after.get(path);
			return !old || !current || !old.equals(current);
		});
		if (!changed || ctx.signal?.aborted || ctx.hasPendingMessages()) return;
		prompted = true;
		pi.appendEntry(KIND, { attempt: 1 });
		return { continue: true, entries: [...event.entries, { type: "custom_message", customType: KIND, display: false,
			content: "Before finishing, challenge your patch once with a small executable counterexample derived from the original public request, not from the implementation or a test you already added. Read the neighboring public transition/caller and vary one relevant input shape, sequence, or option. Assert an externally observable invariant across the whole operation (for example before/after state or provenance of an output), not just that the new line executed or that an internal shape matches. Run the focused probe using the existing local tools and inspect its result; fix only a real contract mismatch, then rerun it. Do not install dependencies, use the network, or look for grader data. If the check cannot run locally, report why without claiming it passed." }] };
	});
}
