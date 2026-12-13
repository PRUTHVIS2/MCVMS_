import React, { createContext, useContext, useEffect, useState } from 'react';
import type { User } from '../types';
import { api } from '../services/api';
import { ApiError, UNAUTHORIZED_EVENT } from '../services/errors';
import { wsService } from '../services/websocket';

interface AuthContextType {
  user: User | null;
  token: string | null;
  isLoading: boolean;
  /** Set when the server could not be reached at the start; the login is kept. */
  startError: string | null;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  hasRole: (roles: string[]) => boolean;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [user, setUser] = useState<User | null>(null);
  const [token, setToken] = useState<string | null>(api.getToken());
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [startError, setStartError] = useState<string | null>(null);

  useEffect(() => {
    const initAuth = async () => {
      const storedToken = api.getToken();
      if (storedToken) {
        try {
          const me = await api.getMe();
          setUser(me);
          setToken(storedToken);
          wsService.connect();
        } catch (err) {
          if (err instanceof ApiError && (err.status === 0 || err.status >= 500)) {
            setStartError(err.message);
          } else {
            api.clearToken();
            setToken(null);
            setUser(null);
          }
        }
      }
      setIsLoading(false);
    };

    initAuth();
  }, []);

  useEffect(() => {
    let checking = false;
    // One refused request is not enough: ask whether the login itself is still valid.
    const checkLogin = async () => {
      if (checking) return;
      checking = true;
      try {
        await api.getMe();
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          api.clearToken();
          wsService.disconnect();
          setToken(null);
          setUser(null);
        }
      } finally {
        checking = false;
      }
    };
    window.addEventListener(UNAUTHORIZED_EVENT, checkLogin);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, checkLogin);
  }, []);

  const login = async (username: string, password: string) => {
    try {
      const res = await api.login(username, password);
      const me = await api.getMe();
      setToken(res.access_token);
      setUser(me);
      wsService.connect();
    } catch (err) {
      api.clearToken();
      setToken(null);
      setUser(null);
      throw err;
    }
  };

  const logout = async () => {
    try {
      await api.logout();
    } catch {
      // ignore logout failure
    } finally {
      setUser(null);
      setToken(null);
      wsService.disconnect();
    }
  };

  const hasRole = (roles: string[]): boolean => {
    if (!user) return false;
    return roles.includes(user.role);
  };

  return (
    <AuthContext.Provider value={{ user, token, isLoading, startError, login, logout, hasRole }}>
      {children}
    </AuthContext.Provider>
  );
};

/** True when the signed-in user has one of the roles; false when nobody is signed in. */
export const useHasRole = (roles: string[]): boolean => useContext(AuthContext)?.hasRole(roles) ?? false;

export const useAuth = (): AuthContextType => {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return context;
};
