"""Non-interactive questions that an owner can answer through an orchestrator."""
import json


def owner_question(name, question, *, changes, command, deferred=(), undo='Nothing', choices=('yes', 'no')):
    """Return one named, structured question; emitting it never grants consent."""
    return 'OWNER_QUESTION ' + json.dumps({
        'name': name, 'question': question, 'changes': changes,
        'deferred': list(deferred), 'undo_first': undo,
        'choices': list(choices), 'proceed': command,
        'answer_via': 'Ask the owner in chat, directly or through the orchestrator. '
                      'The orchestrator may relay the owner\'s real answer and authorize this command; '
                      'a builder never answers for the owner or sets UNATTENDED to bypass this question.',
    }, sort_keys=True)
