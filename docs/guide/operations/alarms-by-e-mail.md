# Get the alarms by e-mail

This page is for the operator who sets up the monitoring. What to do when an alarm comes is in
[Alarms](alarms.md).

Grafana reports its alarms to Healthchecks, which already has the
[four checks from outside](open-to-visitors.md#set-up-the-checks-from-outside) and writes the
e-mails. Until you set this up, the alarms show only in Grafana.

Each alarm gets its own check, because Healthchecks writes only when a check changes. With one check
for all, a certificate that ends in 30 days would hide everything after it. A free account has 20
checks. The 14 alarms, Grafana's sign of life and the test take 16. The checks from outside take 4.

With a checkout and `EDGE_TLS_VM_DIR`, the website check reads the [certificates on the machine in front](machine-in-front.md#renew-the-certificates).
Read warnings in the ping history. While the check is down, a second failure sends no new e-mail.
For the refresh account, `refresh_token_expiring` means the token reports 30 days or less left.
The check stays up for `warning:refresh_token_expiry_unknown` and `warning:refresh_token_unsafe_mode`.
[Check the date or the file permissions](alarms.md#depositar-refresh-certificate).

## Set it up

Set the [names in the commands](../operations.md#names-in-the-commands), and `OBS_SITE_VALUES` to
the file with your settings of the monitoring.

**Do you have the [small monitoring](monitoring.md)?** Then write `values-metrics.yaml` instead of
`values-observability.yaml` in step 5. The other file also collects logs.

**Already getting e-mails?** Keep the Secret and its name in your settings. Use the existing
ping key. After step 2, go straight to step 5.

Before you create the model checks, check that `depositar-disk` reports from the host. If needed,
[set up the disk timer](open-to-visitors.md#set-up-the-checks-from-outside). Delete the two old
checks `depositar-image-filesystem-warning` and `depositar-image-filesystem-critical` in Healthchecks
if they exist. Remove `imageFilesystem` from your settings if present.

1. In Healthchecks, open the project with the four checks, and then **Settings**. Under **API
   Access**, create the **API key** and, for a new site, the **ping key**. The API key can change every check, and
   you need it only for the next step. With the ping key, Grafana can only report.
2. Create the checks. First type this line alone, paste the API key, which doesn't show, and press
    Enter:

    ```bash
    read -rs api_key && export api_key
    ```

    Then run this in a checkout of the version that you install:

    ```bash
    make_check() {
      jq -n --arg slug "$1" --argjson timeout "$2" --argjson grace "$3" --arg name "$4" \
        '{$slug, $name, $timeout, $grace, channels: "*", unique: ["slug"], api_key: env.api_key}' |
        curl --fail --silent --show-error --max-time 20 --output /dev/null \
          --write-out "%{http_code} $4\n" --data @- https://healthchecks.io/api/v3/checks/
    }
    awk '$2 == "uid:" {slug = $3} $1 == "title:" {sub(/^ *title: /, ""); print slug, $0}' \
      deploy/charts/observability/files/*alert*.yaml |
      while read -r slug name; do make_check "$slug" 31536000 3600 "$name"; done
    make_check depositar-grafana 300 600 Grafana
    make_check depositar-test 31536000 3600 "Test alarm"
    unset api_key
    ```

    You should see 16 lines with 201, or with 200 for a check that was there already. The numbers
    are the time in seconds that a check may stay silent: a year for an alarm, and 5 minutes for the
    sign of life, with 10 more as grace. Now revoke the API key in Healthchecks.

3. Put the ping key into a Secret. Run the command, paste the key, press Enter and then Ctrl+D:

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" create secret generic depositarai-healthchecks \
      --from-file=ping-key=/dev/stdin
    ```

4. Write the name of the Secret into your settings file:

    ```yaml
    grafana:
      healthchecks:
        secret: depositarai-healthchecks
    ```

5. [Take the site lease](release.md#show-the-maintenance-page) and update the monitoring. Its Pods
   restart, and the site goes on:

    ```sh
    helm upgrade "$OBS_RELEASE" deploy/charts/observability --namespace "$OBS_NAMESPACE" \
      -f deploy/k3s/values-observability.yaml -f "$OBS_SITE_VALUES" \
      --set-string "productNamespace=$SITE_NAMESPACE"
    ```

    The last lines say where the alarms go. If you changed on Grafana's page who gets which alarm,
    the chart replaces it. If Grafana doesn't start, [go back to the version
    before](monitoring.md#update-it).

6. After some minutes, the check **Grafana** in Healthchecks is up. If it stays new, see
   [Grafana](alarms.md#grafana). Then send a test alarm.

If a later version brings a new alarm, do step 2 again. If you forget it, the first alarm creates
its check, but a day after its end you get one more `DOWN` for no reason.

## Send a test alarm

1. Open a way to Grafana, and leave the command running:

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" port-forward "service/$OBS_RELEASE-obs-grafana" 3000
    ```

2. Open `http://127.0.0.1:3000` and log in. Go to **Alerting**, **Notification configuration**,
   **Contact points**. At **Healthchecks**, click **View**, then **Test**, then **Send test
   notification**.
3. The e-mail `DOWN | Test alarm` comes within a minute or two.
4. In Healthchecks, open the check **Test alarm** and click **Ping Now!**. The e-mail
   `UP | Test alarm` comes. Don't leave this out: while the check is down, a second test sends
   nothing.

## What leaves the site

A report has the name of the alarm, whether it is active or over, the link to its section in
[Alarms](alarms.md), and those of its labels that are called `edge`, `key`, `rule`, `secret` or
`workload`. For an unreadable certificate, it also names the Secret or entry.
For k3s, it gives the subject and usage of the certificate that ends first and how to renew it.
The model alarms name the `role`. The alarm about plain results gives the reason,
`queue` or `planner`. Questions and addresses of visitors are never in it.

A NetworkPolicy can't name a host. So the chart opens port 443 of the four addresses of
`hc-ping.com`, and only for the Pod of Grafana. Another website at one of these addresses would be
open too. If Healthchecks moves, the reports stop, and the check [Grafana](alarms.md#grafana) tells
you.

## Change the ping key

Grafana also keeps the ping key in its database, where its administrators can read it. Who has it
can send false reports, but can't read or change a check. For a new key, revoke the old one in
Healthchecks, create the next, and replace the Secret. The last command lets Grafana start again and
read it:

```sh
kubectl --namespace "$OBS_NAMESPACE" delete secret depositarai-healthchecks
kubectl --namespace "$OBS_NAMESPACE" create secret generic depositarai-healthchecks \
  --from-file=ping-key=/dev/stdin
kubectl --namespace "$OBS_NAMESPACE" delete pod --selector \
  "app.kubernetes.io/instance=$OBS_RELEASE,app.kubernetes.io/component=grafana"
```

To stop the e-mails, empty `grafana.healthchecks.secret`, update the monitoring, revoke the ping
key, and pause the checks.
