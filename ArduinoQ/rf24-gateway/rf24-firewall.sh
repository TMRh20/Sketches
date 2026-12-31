#!/bin/sh
# Firewall for the RF24Gateway mesh on tun_nrf24 (install as /usr/local/sbin/rf24-firewall.sh).
# Mesh -> board: MQTT on the gateway's own address only. Mesh -> elsewhere: nothing new. No IPv6.
# LAN_IF carries the replies back from outside servers.
LAN_IF=wlp3s0
IPT=/usr/sbin/iptables
IP6T=/usr/sbin/ip6tables

# MQTT broker = the gateway's address (ip in rf24gateway.conf). Mosquitto must listen on it.
BROKER=$(sed -n 's/^ip *= *//p' /etc/rf24gateway/rf24gateway.conf)
[ -n "$BROKER" ] || { echo "rf24-firewall: no ip in /etc/rf24gateway/rf24gateway.conf" >&2; exit 1; }

# Remove the previous rules, so running this again doesn't add duplicates
$IPT -D INPUT -i tun_nrf24 -j RF24-IN 2>/dev/null
$IPT -D DOCKER-USER -i tun_nrf24 -j RF24-FWD 2>/dev/null
$IPT -D DOCKER-USER -i $LAN_IF -o tun_nrf24 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT 2>/dev/null
$IPT -F RF24-IN 2>/dev/null; $IPT -X RF24-IN 2>/dev/null
$IPT -F RF24-FWD 2>/dev/null; $IPT -X RF24-FWD 2>/dev/null
$IP6T -D INPUT -i tun_nrf24 -j DROP 2>/dev/null
$IP6T -D FORWARD -i tun_nrf24 -j DROP 2>/dev/null

# Mesh -> board itself
$IPT -N RF24-IN
$IPT -A RF24-IN -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
$IPT -A RF24-IN -p tcp -m tcp -d $BROKER --dport 1883 -j ACCEPT
$IPT -A RF24-IN -j DROP
$IPT -I INPUT -i tun_nrf24 -j RF24-IN

# Mesh -> containers and outside servers (Docker's FORWARD policy is DROP)
$IPT -N RF24-FWD
$IPT -A RF24-FWD -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
# A broker in a container, published on the board's port 1883 (DNAT'd, so it's forwarded)
$IPT -A RF24-FWD -p tcp -m conntrack --ctorigdst $BROKER --ctorigdstport 1883 -j ACCEPT
# Uncomment if nodes resolve names through an outside DNS server
#$IPT -A RF24-FWD -p udp --dport 53 -j ACCEPT
$IPT -A RF24-FWD -j DROP
$IPT -I DOCKER-USER -i tun_nrf24 -j RF24-FWD

# Replies from outside servers back to the mesh (no NAT: the LAN router routes 10.1.3.0/24 to the board)
$IPT -I DOCKER-USER -i $LAN_IF -o tun_nrf24 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT

# No IPv6 from the mesh (the interface gets a link-local address even though the mesh is IPv4)
$IP6T -I INPUT -i tun_nrf24 -j DROP
$IP6T -I FORWARD -i tun_nrf24 -j DROP
