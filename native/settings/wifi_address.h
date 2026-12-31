#ifndef KL_WIFI_ADDRESS_H
#define KL_WIFI_ADDRESS_H

#include <arpa/inet.h>
#include <ifaddrs.h>
#include <net/if.h>
#include <string.h>

/* Bind only the current Wi-Fi interface, never all network interfaces. */
static inline int wifi_ip(char address[INET_ADDRSTRLEN], char *netmask) {
    struct ifaddrs *interfaces;
    if (getifaddrs(&interfaces)) return -1;
    int result = -1;
    for (const struct ifaddrs *it = interfaces; it; it = it->ifa_next) {
        if (strcmp(it->ifa_name, "wlan0") || !it->ifa_addr ||
            it->ifa_addr->sa_family != AF_INET || !(it->ifa_flags & IFF_UP)) continue;
        const struct sockaddr_in *ip = (const struct sockaddr_in *)it->ifa_addr;
        if (ip->sin_addr.s_addr && inet_ntop(AF_INET, &ip->sin_addr, address, INET_ADDRSTRLEN)) {
            const struct sockaddr_in *mask = (const struct sockaddr_in *)it->ifa_netmask;
            if (!mask || !inet_ntop(AF_INET, &mask->sin_addr, netmask, INET_ADDRSTRLEN)) continue;
            result = 0;
            break;
        }
    }
    freeifaddrs(interfaces);
    return result;
}

#endif
