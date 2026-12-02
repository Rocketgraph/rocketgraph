const express = require("express");
const OpenAI = require("openai");

const app = express();
const openai = new OpenAI();

app.get("/summary", async (req, res) => {
  const completion = await openai.chat.completions.create({
    model: "gpt-4o-mini",
    messages: [{ role: "user", content: "Say hi" }],
  });
  res.json({ text: completion.choices[0].message.content });
});

app.listen(3000);
