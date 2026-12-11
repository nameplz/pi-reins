import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const SECTION = "reins_behavior_probe";
const ORDER_SENSITIVE = /\b(?:order(?:ing)?|preceden(?:ce|t)|priority|inherits?|inherited|inheritance|overrid(?:e|es|ing))\b/i;
const GUIDANCE = "For order-sensitive changes, check which result wins through an existing public caller with distinguishable inputs. A test that only mirrors the implementation can pass with the wrong precedence. Use the requested behavior and existing callers as the oracle while preserving compatibility.";

/** Experimental, explicit opt-in. Does not load fixtures, add tools, or force another turn. */
export default function behaviorProbe(pi: ExtensionAPI) {
	pi.on("before_agent_start", (event) => {
		delete event.systemPromptOptions.sections[SECTION];
		if (event.messageType === "user" && ORDER_SENSITIVE.test(event.prompt)) {
			event.systemPromptOptions.sections[SECTION] = GUIDANCE;
		}
	});
}
