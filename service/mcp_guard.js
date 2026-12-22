// Pi extension: checks each MCP tool call, including calls from codemode, with TracePilot first.
export default function register(pi) {
  const servers = Object.keys(JSON.parse(process.env.TRACEPILOT_SERVERS || '{}'))
    .map(key => ({key, prefix: 'mcp__' + key.replace(/[^a-zA-Z0-9_]/g, '_') + '__'}));
  pi.on('tool_call', async (event, ctx) => {
    const server = servers.find(item => event.toolName.startsWith(item.prefix));
    if (!server) return;
    let id;
    while (true) {
      let answer;
      try {
        const response = await fetch(process.env.RUN_URL + '/mcp-permission', {
          method: 'POST', signal: ctx.signal,
          headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + process.env.RUN_TOKEN},
          body: JSON.stringify({server: server.key, tool: event.toolName.slice(server.prefix.length), arguments: event.input, id})
        });
        if (!response.ok) throw new Error('HTTP ' + response.status);
        answer = await response.json();
      } catch (error) {
        return {block: true, reason: 'Could not check the tool permission: ' + error.message};
      }
      if (answer.decision === 'allow') return;
      if (answer.decision !== 'pending') return {block: true, reason: answer.reason};
      id = answer.id;
      await new Promise(resolve => setTimeout(resolve, 1500));
    }
  });
}
