package ru.portfolio.approval;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.PosixFilePermissions;
import java.security.SecureRandom;
import java.util.Base64;
import java.util.Properties;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.HttpMethod;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.core.userdetails.User;
import org.springframework.security.core.userdetails.UserDetailsService;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.security.provisioning.InMemoryUserDetailsManager;
import org.springframework.security.web.SecurityFilterChain;

@Configuration
class SecurityConfig {
    enum Account {
        AUTHOR("author"), LEAD("lead"), FINANCE("finance");

        final String username;

        Account(String username) {
            this.username = username;
        }

        static Account forUsername(String username) {
            return valueOf(username.toUpperCase(java.util.Locale.ROOT));
        }
    }

    @Bean
    UserDetailsService localUsers(@Value("${app.home}") Path home) throws IOException {
        Files.createDirectories(home);
        Path file = home.resolve("local-logins.properties");
        var passwords = new Properties();
        if (Files.notExists(file)) {
            var random = new SecureRandom();
            for (Account role : Account.values()) {
                byte[] password = new byte[24];
                random.nextBytes(password);
                passwords.setProperty(role.username, Base64.getUrlEncoder().withoutPadding().encodeToString(password));
            }
            if (Files.getFileStore(home).supportsFileAttributeView("posix")) {
                Files.createFile(file, PosixFilePermissions.asFileAttribute(PosixFilePermissions.fromString("rw-------")));
            } else {
                Files.createFile(file);
            }
            try (var stream = Files.newOutputStream(file, StandardOpenOption.WRITE)) {
                passwords.store(stream, "Generated credentials for this local workspace");
            }
        } else {
            try (var stream = Files.newInputStream(file)) {
                passwords.load(stream);
            }
        }
        var encoder = new BCryptPasswordEncoder();
        var users = new InMemoryUserDetailsManager();
        for (Account role : Account.values()) {
            String password = passwords.getProperty(role.username);
            if (password == null || password.length() != 32) {
                throw new IllegalStateException("Некорректный файл локальных учётных записей.");
            }
            users.createUser(User.withUsername(role.username)
                    .password("{bcrypt}" + encoder.encode(password)).roles(role.name()).build());
        }
        return users;
    }

    @Bean
    SecurityFilterChain web(HttpSecurity http) throws Exception {
        return http.authorizeHttpRequests(routes -> routes
                .requestMatchers("/signin", "/style.css", "/error").permitAll()
                .requestMatchers("/api/rules").hasRole("LEAD")
                .requestMatchers(HttpMethod.GET, "/api/events.csv").hasRole("LEAD")
                .requestMatchers(HttpMethod.POST, "/api/requests").hasRole("AUTHOR")
                .anyRequest().authenticated())
            .formLogin(form -> form.loginPage("/signin").loginProcessingUrl("/login")
                    .failureUrl("/signin?error").defaultSuccessUrl("/", true).permitAll())
            .headers(headers -> headers.contentSecurityPolicy(csp -> csp.policyDirectives(
                    "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")))
            .logout(logout -> logout.logoutSuccessUrl("/signin?logout"))
            .build();
    }
}
