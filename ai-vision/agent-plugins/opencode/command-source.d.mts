type CommandClient = {
  command: {
    list(options: { query: { directory?: string }; signal: AbortSignal }): Promise<{
      data?: readonly { name: string }[];
    }>;
  };
};

export function isOpenCodeSkillCommand(
  client: CommandClient | undefined,
  directory: string | undefined,
  name: string,
): Promise<boolean>;
