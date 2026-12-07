export async function isOpenCodeSkillCommand(client, directory, name) {
  try {
    const result = await client?.command?.list({ query: { directory }, signal: AbortSignal.timeout(2000) });
    return result?.data?.find(command => command.name === name)?.source === 'skill';
  } catch {
    return false;
  }
}
