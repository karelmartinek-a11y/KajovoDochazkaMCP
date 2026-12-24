export function fixturePassword(role: "USER" | "ADMIN"): string {
  const name = `DAGMAR_E2E_${role}_PASSWORD`;
  const value = process.env[name];
  if (!value) throw new Error(`Set ${name} for the isolated E2E fixture.`);
  return value;
}
