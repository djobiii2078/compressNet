#!/bin/bash 

# set bbr and max forwarding for performance
cp net.conf.example /etc/sysctl.d/99-edge-proxy.conf 
sysctl --system

# set wireguard mtu to match cameroon carrier tunnel sizes : MTU 1280

cp client-wg.conf.example /etc/wireguard/wg0.conf 
