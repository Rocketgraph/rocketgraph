const { Pool } = require("pg");

const pool = new Pool({ connectionString: process.env.DATABASE_URL });

async function getOrder(id) {
  const result = await pool.query("SELECT * FROM orders WHERE id = $1", [id]);
  return result.rows[0];
}

async function placeOrder(userId, items) {
  const client = await pool.connect();
  try {
    await client.query("BEGIN");
    const order = await client.query("INSERT INTO orders (user_id) VALUES ($1) RETURNING id", [userId]);
    for (const item of items) {
      await client.query("INSERT INTO order_items (order_id, sku, qty) VALUES ($1, $2, $3)", [order.rows[0].id, item.sku, item.qty]);
    }
    await client.query("COMMIT");
    return order.rows[0].id;
  } catch (err) {
    await client.query("ROLLBACK");
    throw err;
  } finally {
    client.release();
  }
}

async function expireStaleCarts() {
  await pool.query("DELETE FROM carts WHERE updated_at < now() - interval '1 day'");
}

module.exports = { getOrder, placeOrder, expireStaleCarts };
