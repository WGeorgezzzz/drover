export function openFor(task, owner) {
  return (
    task.ball_owner === owner && !["done", "cancelled"].includes(task.status)
  );
}
export function seedProgress(done, total) {
  const count = Math.max(0, Math.min(12, Math.trunc(Number(total) || 0)));
  const filled = Math.max(0, Math.min(count, Math.trunc(Number(done) || 0)));
  return "●".repeat(filled) + "○".repeat(count - filled);
}
