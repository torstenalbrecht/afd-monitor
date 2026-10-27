FROM alpine:3.20
RUN apk add --no-cache tor && mkdir -p /var/lib/tor/hidden_service && chown -R tor /var/lib/tor && chmod 700 /var/lib/tor/hidden_service
COPY torrc.template /etc/tor/torrc.template
COPY entrypoint.sh /entrypoint.sh
# Ausfuehrungsrecht und Zeilenenden unabhaengig davon setzen, wie die Datei entpackt wurde
RUN sed -i 's/\r$//' /entrypoint.sh && chmod 755 /entrypoint.sh
USER tor
ENTRYPOINT ["/entrypoint.sh"]
