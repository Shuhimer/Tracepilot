// Pi extension loaded only for runs that selected an A2A peer.
import {spawn} from 'node:child_process';
import {fileURLToPath} from 'node:url';

export default function register(pi) {
  const agents = JSON.parse(process.env.TRACEPILOT_AGENTS);
  pi.registerTool({
    name: 'a2a_message',
    label: 'A2A message',
    description: 'Send a text request to one of the selected agents, or answer its question. The agent remembers this chat. '
      + 'Agents only see files that the user mentioned with @ and that you list in "files". Long tasks are awaited. '
      + 'With "check", fetch the result of an unfinished task instead of sending a message. Agents: ' + JSON.stringify(agents),
    parameters: {
      type: 'object',
      properties: {
        agent: {type: 'string', enum: Object.keys(agents)},
        message: {type: 'string', maxLength: 16000},
        files: {type: 'array', items: {type: 'string'}, maxItems: 10, description: 'Workspace paths that the user mentioned with @'},
        check: {type: 'boolean'}
      },
      required: ['agent']
    },
    async execute(_id, args, signal) {
      const result = await new Promise((resolve, reject) => {
        const child = spawn('python', [fileURLToPath(new URL('./agent_call.py', import.meta.url))], {signal, stdio: ['pipe', 'pipe', 'inherit']});
        const chunks = [];
        child.stdout.on('data', chunk => chunks.push(chunk));
        child.on('error', reject);
        child.on('close', () => {
          try { resolve(JSON.parse(Buffer.concat(chunks).toString())); }
          catch { reject(new Error('A2A request failed')); }
        });
        child.stdin.on('error', () => {});
        child.stdin.end(JSON.stringify(args));
      });
      if (result.error) throw new Error(result.error);
      const {text, state, ...rest} = result;
      const extra = Object.entries(rest).filter(([, value]) => value && value.length !== 0).map(([key, value]) => key + ': ' + JSON.stringify(value));
      return {content: [{type: 'text', text: [state, text, ...extra].filter(Boolean).join('\n') || 'Empty response'}], details: {agent: args.agent}};
    }
  });
}
