const express = require("express");
const db = require("./db");
const { runTriageAgent } = require("./agent");

const app = express();
app.use(express.json());

// Pretend auth: the gateway forwards the user id.
app.use((req, res, next) => {
  req.user = { id: req.header("x-user-id") || "anonymous" };
  next();
});

app.get("/orders/:id", async (req, res) => {
  const order = await db.getOrder(req.params.id);
  if (!order) return res.status(404).json({ error: "not found" });
  res.json(order);
});

app.post("/orders", async (req, res, next) => {
  try {
    const fx = await fetch("https://api.exchangerate.example/latest?base=USD").then((r) => r.json());
    const id = await db.placeOrder(req.user.id, req.body.items);
    res.status(201).json({ id, currency: fx.base });
  } catch (err) {
    next(err);
  }
});

app.post("/tickets/triage", async (req, res) => {
  const result = await runTriageAgent(req.body);
  res.json(result);
});

// Housekeeping job.
setInterval(db.expireStaleCarts, 60 * 60 * 1000);

app.use((err, req, res, next) => {
  console.error(err);
  res.status(500).json({ error: "internal error" });
});

app.listen(3000, () => console.log("shop listening on 3000"));
