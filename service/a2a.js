// Pi extension loaded only for runs that selected an A2A peer.
export default function register(pi) {
  const agents = JSON.parse(process.env.TRACEPILOT_AGENTS);
  pi.registerTool({
    name: 'a2a_message',
    label: 'A2A message',
    description: 'Send a text request to one of the selected agents: ' + JSON.stringify(agents),
    parameters: {
      type: 'object',
      properties: {
        agent: {type: 'string', enum: Object.keys(agents)},
        message: {type: 'string', minLength: 1, maxLength: 16000}
      },
      required: ['agent', 'message']
    },
    async execute(_id, args, signal) {
      const response = await fetch(process.env.RUN_URL + '/a2a', {
        method: 'POST', signal,
        headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + process.env.RUN_TOKEN},
        body: JSON.stringify(args)
      });
      if (!response.ok) {
        const problem=await response.json().catch(()=>({}));
        throw new Error(problem.message || 'A2A request failed (' + response.status + ')');
      }
      const {text, state} = await response.json();
      return {content: [{type: 'text', text: [state, text].filter(Boolean).join('\n') || 'Empty response'}], details: {agent: args.agent}};
    }
  });
}
