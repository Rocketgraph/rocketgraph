// A small tool-calling support-ticket triage agent.
const Anthropic = require("@anthropic-ai/sdk");
const { TOOL_DEFINITIONS, runTool } = require("./tools");

const MODEL = "claude-sonnet-4-5";
const MAX_STEPS = 4;
const AUTO_RESOLVE_THRESHOLD = 0.8;

async function runTriageAgent(ticket, client) {
  const anthropic = client || new Anthropic();
  const messages = [
    {
      role: "user",
      content: `Triage this ticket. Answer with JSON {"action": string, "confidence": number}.\n\n${ticket.text}`,
    },
  ];

  for (let step = 0; step < MAX_STEPS; step++) {
    const response = await anthropic.messages.create({
      model: MODEL,
      max_tokens: 1024,
      tools: TOOL_DEFINITIONS,
      messages,
    });
    messages.push({ role: "assistant", content: response.content });

    if (response.stop_reason !== "tool_use") {
      const textBlock = response.content.find((block) => block.type === "text");
      const verdict = JSON.parse(textBlock ? textBlock.text : "{}");
      if (verdict.confidence >= AUTO_RESOLVE_THRESHOLD) {
        return { action: verdict.action, decidedBy: "agent", confidence: verdict.confidence };
      }
      return { action: "escalate", decidedBy: "human", confidence: verdict.confidence };
    }

    const results = [];
    for (const block of response.content) {
      if (block.type !== "tool_use") continue;
      let output;
      try {
        output = await runTool(block.name, block.input);
      } catch (err) {
        output = { error: err.message };
      }
      results.push({ type: "tool_result", tool_use_id: block.id, content: JSON.stringify(output) });
    }
    messages.push({ role: "user", content: results });
  }

  return { action: "escalate", decidedBy: "human", confidence: 0 };
}

module.exports = { runTriageAgent };
