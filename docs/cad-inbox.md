# Local CAD inbox

The optional watcher runs the existing sheet review pipeline on local millimetre drawings. There is no GUI automation, remote inference, simulation, account access or payment. A T3 conversion still requires compatible software.

## Operating the inbox

Place complete DWG or DXF files in the top of the dedicated inbox. Open `查看結果.html` for status, links to simplified DXFs and review reports. The page refreshes every ten seconds while open. Check the time of its last update. It is a static local file, so closing it leaves the watcher running. A stopped process cannot update the status.

Only the top level and explicitly listed extra files are scanned. Files starting with a dot or tilde and symbolic links are skipped. The watcher waits for at least five seconds of stable metadata and processes a temporary copy. Prefer copying with a temporary extension and renaming after completion for slow transfers. Keep the reports in place. Drops with identical content and extension reuse previous reports, including T3 holds. Change the actual geometry or supply a converted copy for a fresh analysis. Annual or repeated design revisions are distinguished by content. Failed worker attempts are retried after an input change or a watcher restart. A report records processing even if no rooms are suitable. Read the status and boundary count before using any result.

## Setup

Use an absolute path to a trusted UTF-8 JSON config outside the drop directory, with these keys.

- `root` is an absolute path to the dedicated local inbox.
- `converter` is the absolute path to the existing dwg2dxf executable.
- `graph` is the absolute path to a trusted CAD2Graph checkout.
- `pythonpath` is the same dependency search path as the working sheet review installation.
- `extra_files` is an optional list of exact absolute DWG or DXF filenames.

Run `pythonw.exe pipeline/cad_inbox.py CONFIG` on Windows with the project environment. Add `--stop` to request shutdown after the current job. Wait for the stopped message before restarting. Only one watcher uses a config at a time. Running the app does not register a startup task. The log, lock and stop flag sit beside the config. Job diagnostics and history are local under `results`. Do not publish the config, inbox or logs.
