FROM nginx:alpine

# Where nginx forwards API calls. On Cloud Run set this to the backend service URL.
# No trailing slash.
ENV BACKEND_URL=http://backend:8080
# Only fill in BACKEND_URL, so nginx's own $variables are left alone.
ENV NGINX_ENVSUBST_FILTER=^BACKEND_URL$

COPY index.html styles.css app.js /usr/share/nginx/html/
COPY default.conf /etc/nginx/templates/default.conf.template

EXPOSE 8080

CMD ["nginx", "-g", "daemon off;"]
