FROM nginx:alpine

WORKDIR /usr/share/nginx/html
COPY index.html .
COPY default.conf /etc/nginx/conf.d/default.conf

EXPOSE 8080

CMD ["nginx", "-g", "daemon off;"]
