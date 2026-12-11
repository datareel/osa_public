To use Finviz Elite you must purchase a monthly or yearly subsciption.

To set up your Finviz Elite API key, you must be an active subscriber
to the Finviz Elite plan. Once subscribed, you can generate and manage
your custom token directly through your account dashboard

Log In: Navigate to Finviz and sign in to your Elite account

Access API Settings: Click on your account profile in the top
right-hand corner of the homepage

Navigate to Space: Select API and Exports from the dropdown menu.

Generate Token: In the API section, click Get a new token (or copy
your existing custom token)

Store the token as an env var on the workstation — never in the
repo. Keep it in a file only you can read and source it from your cron
wrapper:

umask 077
echo "export FINVIZ_AUTH_TOKEN='your_token_here'" > ~/.finviz_auth
chmod 600 ~/.finviz_auth
source ~/.finviz_auth

