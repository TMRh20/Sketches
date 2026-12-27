#!/bin/sh
# Firewall for the RF24Gateway mesh on tun_nrf24 (install as /usr/local/sbin/rf24-firewall.sh).
# Mesh -> board and mesh -> elsewhere (forwarded): MQTT only.
# LAN_IF carries the replies back from outside servers.
LAN_IF=wlp3s0
IPT=/usr/sbin/iptables

# Remove the previous rules, so running this again doesn't add duplicates
$IPT -D INPUT -i tun_nrf24 -j RF24-IN 2>/dev/null
$IPT -D DOCKER-USER -i tun_nrf24 -j RF24-FWD 2>/dev/null
$IPT -D DOCKER-USER -i $LAN_IF -o tun_nrf24 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT 2>/dev/null
$IPT -F RF24-IN 2>/dev/null; $IPT -X RF24-IN 2>/dev/null
$IPT -F RF24-FWD 2>/dev/null; $IPT -X RF24-FWD 2>/dev/null

# Mesh -> board itself
$IPT -N RF24-IN
$IPT -A RF24-IN -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
$IPT -A RF24-IN -p tcp -m tcp --dport 1883 -j ACCEPT
$IPT -A RF24-IN -j DROP
$IPT -I INPUT -i tun_nrf24 -j RF24-IN

# Mesh -> containers and outside servers (Docker's FORWARD policy is DROP)
$IPT -N RF24-FWD
$IPT -A RF24-FWD -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
$IPT -A RF24-FWD -p tcp -m conntrack --ctorigdstport 1883 -j ACCEPT
# Uncomment if nodes resolve names through an outside DNS server
#$IPT -A RF24-FWD -p udp --dport 53 -j ACCEPT
$IPT -A RF24-FWD -j DROP
$IPT -I DOCKER-USER -i tun_nrf24 -j RF24-FWD

# Replies from outside servers back to the mesh (no NAT: the LAN router routes 10.1.3.0/24 to the board)
$IPT -I DOCKER-USER -i $LAN_IF -o tun_nrf24 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
