import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const ENTRY = "reins-compaction-hint";
const SECTION = "reins_compacted_tool_output";
const STOCK_TOOL_SUMMARY_LIMIT = 2000;
const NOTE = "An earlier tool result was shortened for context compaction. If a detail from it matters now, verify it against the original file or a safe, narrowly scoped read. Do not assume that the summary contains the full output.";

/** Explicit test-only extension. Does not replace compaction or capture tool output. */
export default function compactionHint(pi: ExtensionAPI) {
	let shortenedOutput = false;

	pi.on("session_before_compact", ({ preparation }) => {
		shortenedOutput = [...preparation.messagesToSummarize, ...preparation.turnPrefixMessages].some((message) =>
			message.role === "toolResult" && message.content.reduce((length, block) =>
				length + (block.type === "text" ? block.text.length : 0), 0) > STOCK_TOOL_SUMMARY_LIMIT
		);
	});
	pi.on("session_compact_failed", () => { shortenedOutput = false; });
	pi.on("session_compact", ({ compactionEntry, fromExtension }) => {
		if (shortenedOutput && !fromExtension) pi.appendEntry(ENTRY, compactionEntry.id);
		shortenedOutput = false;
	});
	pi.on("before_agent_start", (event, ctx) => {
		delete event.systemPromptOptions.sections[SECTION];
		if (event.messageType !== "user") return;
		const branch = ctx.sessionManager.getBranch();
		const index = branch.findLastIndex((entry) => entry.type === "compaction");
		if (index < 0) return;
		const following = branch.slice(index + 1);
		if (!following.some((entry) => entry.type === "custom" && entry.customType === ENTRY
			&& entry.data === branch[index].id)) return;
		if (following.some((entry) => entry.type === "message" && entry.message.role === "assistant"
			&& entry.message.stopReason !== "error" && entry.message.stopReason !== "aborted")) return;
		event.systemPromptOptions.sections[SECTION] = NOTE;
	});
}
