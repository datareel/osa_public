The SIP runs are started by the SIP process manager (not cron). See what it is doing:

~/git/osa_public/automate/osa_sip_manager.sh status

Today's planned runs (a simulation with the learned run times):

~/git/osa_public/automate/osa_sip_manager.sh plan

To run SIP now (after the current run; fast or slim for a quicker run):

~/git/osa_public/automate/osa_sip_manager.sh run
~/git/osa_public/automate/osa_sip_manager.sh run fast

Pause / resume new runs, stop the current one, the last runs:

~/git/osa_public/automate/osa_sip_manager.sh pause
~/git/osa_public/automate/osa_sip_manager.sh resume
~/git/osa_public/automate/osa_sip_manager.sh stop-run
~/git/osa_public/automate/osa_sip_manager.sh history

Start / stop the manager. Its built-in supervisor restarts it within seconds if it crashes or hangs; cron's
"ensure" process check (every minute) is the backstop, unless osa_update.sh paused cron. For a long break use
pause, not stop - cron starts a stopped manager again within a minute:

~/git/osa_public/automate/osa_sip_manager.sh start
~/git/osa_public/automate/osa_sip_manager.sh stop --wait 300

Change its timing and settings: copy what you change from the example into the config, then reload:

cat ~/git/osa_public/automate/osa_sip_manager.config.example.json
vi ~/osa_data/var/osa_sip_manager/config.json
~/git/osa_public/automate/osa_sip_manager.sh reload
~/git/osa_public/automate/osa_sip_manager.sh plan

Without the manager, a run by hand still works (it skips itself if a run is already going):

. ~/.finviz_auth; ~/git/osa_public/automate/run_osa_sip_model.sh

~/git/osa_public/automate/osa_update.sh status
