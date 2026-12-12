run shell command in persistent bash session on user's machine; starts in working directory, keeps state
prefer short outputs, target reads, filter, paginate
returns when finished, or earlier with [note] when long or waits for input: call again with `input` to answer, \u0003 codes supported, no arguments to wait, `reset` to end
long-running command: `background` true in own session, or alone if session already running; automatically notifies when finished
multiple parallel calls in one response need own `session` each