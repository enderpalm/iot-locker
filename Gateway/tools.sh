# Testing helpers. From this folder: source tools.sh
#   gw_watch            show everything the gateway user may read (locker/gateway/waiting, feedback, enroll/cmd)
#   as_gateway -t T -m M  publish as the gateway, e.g. as_gateway -t locker/gateway/presence -m '{"present": true}'
# Both go over the internet with TLS, the same way gateway.py does, and read MQTT_HOST and MQTT_PASSWORD from .env.
H=$(sed -n 's/^MQTT_HOST=//p' .env); GP=$(sed -n 's/^MQTT_PASSWORD=//p' .env)
gw_watch() { mosquitto_sub -h "$H" -p 8883 --capath /etc/ssl/certs -u gateway -P "$GP" -v -t 'locker/gateway/#'; }
as_gateway() { mosquitto_pub -h "$H" -p 8883 --capath /etc/ssl/certs -u gateway -P "$GP" -q 1 "$@"; }
