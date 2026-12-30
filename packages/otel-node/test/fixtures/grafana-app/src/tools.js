// Tools the triage agent can call.
const ORDERS = {
  "A-1": { id: "A-1", status: "shipped", total: 42 },
  "A-2": { id: "A-2", status: "lost", total: 99 },
};

const TOOL_DEFINITIONS = [
  {
    name: "lookup_order",
    description: "Look up an order by id",
    input_schema: {
      type: "object",
      properties: { order_id: { type: "string" } },
      required: ["order_id"],
    },
  },
];

function validateOrderInput(input) {
  if (!input || typeof input.order_id !== "string") {
    const err = new Error("invalid input: order_id must be a string");
    err.name = "ValidationError";
    throw err;
  }
}

async function runTool(name, input) {
  if (name === "lookup_order") {
    validateOrderInput(input);
    const order = ORDERS[input.order_id];
    if (!order) throw new Error(`order ${input.order_id} not found`);
    return order;
  }
  throw new Error(`unknown tool ${name}`);
}

module.exports = { TOOL_DEFINITIONS, runTool };
